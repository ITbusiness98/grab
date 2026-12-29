#!/usr/bin/env python3
"""
Grab - download YouTube videos (up to 4K / 8K) or MP3 audio.

One-time setup:
    python3 -m pip install -U "yt-dlp[default]" imageio-ffmpeg
    brew install deno            (or: curl -fsSL https://deno.land/install.sh | sh)

Run:
    python3 grab.py

It opens in your web browser. Everything runs on your own computer.
Keep the Terminal window open while you use it; press Ctrl+C there to quit.
"""

import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled
except ImportError:
    sys.exit('Missing yt-dlp. Install it with:\n  python3 -m pip install -U "yt-dlp[default]" imageio-ffmpeg')

SYSTEM = platform.system()  # "Darwin", "Windows", "Linux"
OS_NAME = {"Darwin": "mac", "Windows": "windows"}.get(SYSTEM, "linux")
CONFIG_PATH = Path.home() / ".grab_downloader.json"
TOKEN = secrets.token_urlsafe(24)
PORT = 0
ANSI = re.compile(r"\x1b\[[0-9;]*m|\[[0-9;]*m")


# --------------------------------------------------------------------------
# Tools: ffmpeg, encoders, JavaScript runtime
# --------------------------------------------------------------------------
ENCODER_ORDER = ["hevc_videotoolbox", "h264_videotoolbox", "hevc_nvenc", "h264_nvenc",
                 "h264_qsv", "h264_amf", "libx264"]
ENCODER_LABEL = {
    "hevc_videotoolbox": "Apple hardware encoder, fast",
    "h264_videotoolbox": "Apple hardware encoder, fast",
    "hevc_nvenc": "NVIDIA GPU, fast", "h264_nvenc": "NVIDIA GPU, fast",
    "h264_qsv": "Intel GPU, fast", "h264_amf": "AMD GPU, fast",
    "libx264": "software encoder, can be slow for 4K",
}


def find_ffmpeg():
    candidates = []
    if shutil.which("ffmpeg"):
        candidates.append(shutil.which("ffmpeg"))
    try:
        import imageio_ffmpeg
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    best = (None, set(), -1)
    for path in candidates:
        try:
            out = subprocess.run([path, "-hide_banner", "-encoders"], capture_output=True,
                                 text=True, timeout=20).stdout
        except Exception:
            continue
        encs = {e for e in ENCODER_ORDER if re.search(rf"\s{e}\s", out)}
        score = 3 if any("videotoolbox" in e or "nvenc" in e for e in encs) else (1 if encs else 0)
        if score > best[2]:
            best = (path, encs, score)
    return best[0], best[1]


FFMPEG, ENCODERS = find_ffmpeg()
ENCODER = next((e for e in ENCODER_ORDER if e in ENCODERS), None)


def find_js_runtime():
    deno = shutil.which("deno")
    if not deno:
        home_deno = Path.home() / ".deno" / "bin" / ("deno.exe" if SYSTEM == "Windows" else "deno")
        if home_deno.exists():
            deno = str(home_deno)
    if not deno and SYSTEM == "Darwin":
        for p in ("/opt/homebrew/bin/deno", "/usr/local/bin/deno"):
            if os.path.exists(p):
                deno = p
                break
    if deno:
        return {"deno": {"path": deno}}, "Deno"
    node = shutil.which("node")
    if node:
        return {"node": {"path": node}}, "Node"
    return None, None


JS_RUNTIMES, JS_NAME = find_js_runtime()
try:
    import yt_dlp_ejs  # noqa: F401
    HAS_EJS = True
except Exception:
    HAS_EJS = False


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {}


def save_config(cfg):
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    except Exception:
        pass


CONFIG = load_config()
if not CONFIG.get("folder") or not os.path.isdir(CONFIG["folder"]):
    CONFIG["folder"] = str(Path.home() / "Downloads")


def display_path(p):
    home = str(Path.home())
    return "~" + p[len(home):] if p.startswith(home) else p


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def base_opts():
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "playlist_items": "1",
            "noprogress": True}
    if FFMPEG:
        opts["ffmpeg_location"] = FFMPEG
    if JS_RUNTIMES:
        opts["js_runtimes"] = JS_RUNTIMES
    return opts


def friendly_error(e):
    msg = ANSI.sub("", str(e)).replace("ERROR: ", "").strip()
    low = msg.lower()
    if "certificate_verify_failed" in low:
        return ("Secure connection failed. On a Mac, open Applications → Python 3.x and "
                "double-click 'Install Certificates.command'.")
    if "private video" in low:
        return "This video is private."
    if "confirm your age" in low:
        return "This video is age-restricted, so YouTube needs a signed-in account to show it."
    if "not a bot" in low:
        return "YouTube asked to confirm you're not a bot. Wait a few minutes and try again."
    if "members-only" in low or "join this channel" in low:
        return "This video is for channel members only."
    if "video unavailable" in low or "this video is not available" in low:
        return "This video is unavailable."
    if "unsupported url" in low or "is not a valid url" in low:
        return "That doesn't look like a YouTube link."
    if "http error 403" in low:
        return ("YouTube refused the download. Updating usually fixes this:  "
                'python3 -m pip install -U "yt-dlp[default]"')
    if "requested format is not available" in low:
        return "That quality isn't available for this video any more. Try another one."
    return msg[:400] or "Something went wrong."


def fmt_size(n):
    if not n:
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}" if n < 10 else f"{n:.0f} {unit}"
        n /= 1024


def fsize(f, duration):
    s = f.get("filesize") or f.get("filesize_approx")
    if not s and f.get("tbr") and duration:
        s = f["tbr"] * 125 * duration
    return s or 0


def res_label(res):
    return {4320: "8K", 2160: "4K"}.get(res, f"{res}p")


def codec_name(vcodec):
    v = (vcodec or "").lower()
    if v.startswith(("avc", "h264")):
        return "H.264"
    if v.startswith(("hvc", "hev", "h265")):
        return "HEVC"
    if v.startswith("av01"):
        return "AV1"
    if v.startswith("vp9") or v.startswith("vp09"):
        return "VP9"
    return v.split(".")[0].upper() or "?"


# --------------------------------------------------------------------------
# Fetch video info and available qualities
# --------------------------------------------------------------------------
def fetch_info(url):
    with yt_dlp.YoutubeDL(base_opts() | {"skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    from_playlist = False
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ValueError("This playlist has no videos I can download.")
        info, from_playlist = entries[0], True
    if info.get("is_live"):
        raise ValueError("Live streams can't be downloaded while they're live.")

    duration = info.get("duration") or 0
    fmts = info.get("formats") or []

    audio = [f for f in fmts if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
    best_audio = max(audio, key=lambda f: (f.get("abr") or 0), default=None)
    audio_size = fsize(best_audio, duration) if best_audio else 0

    groups = {}
    for f in fmts:
        if f.get("vcodec") in (None, "none") or not f.get("height"):
            continue
        w, h = f.get("width"), f.get("height")
        res = min(w, h) if w else h
        if res < 140:
            continue
        g = groups.setdefault(res, {"fps": 0, "hdr": False, "items": []})
        g["fps"] = max(g["fps"], round(f.get("fps") or 30))
        if (f.get("dynamic_range") or "SDR") != "SDR":
            g["hdr"] = True
        g["items"].append(f)

    qualities = []
    for res in sorted(groups, reverse=True):
        g = groups[res]
        sdr = [f for f in g["items"] if (f.get("dynamic_range") or "SDR") == "SDR"] or g["items"]
        top = [f for f in sdr if round(f.get("fps") or 30) == max(round(x.get("fps") or 30) for x in sdr)]
        avc = [f for f in top if codec_name(f.get("vcodec")) == "H.264"]
        pick = avc[0] if avc else max(top, key=lambda f: fsize(f, duration))
        codecs = sorted({codec_name(f.get("vcodec")) for f in top})
        size = fsize(pick, duration) + (audio_size if pick.get("acodec") in (None, "none") else 0)
        qualities.append({
            "res": res, "label": res_label(res), "fps": max(round(f.get("fps") or 30) for f in sdr),
            "hdr": g["hdr"], "native": bool(avc),
            "codec": "H.264" if avc else ("VP9" if "VP9" in codecs else "AV1" if "AV1" in codecs else codecs[0]),
            "size": fmt_size(size),
        })

    audio_sizes = {k: fmt_size(duration * k * 125) for k in (128, 192, 256, 320)} if duration else {}

    return {
        "id": info.get("id"),
        "url": info.get("webpage_url") or url,
        "title": info.get("title") or "Untitled",
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": duration,
        "thumbnail": info.get("thumbnail"),
        "qualities": qualities,
        "audio_sizes": audio_sizes,
        "from_playlist": from_playlist,
    }


# --------------------------------------------------------------------------
# Downloads
# --------------------------------------------------------------------------
JOBS = {}


class Job:
    def __init__(self):
        self.id = uuid.uuid4().hex
        self.state = "running"        # running | done | error | cancelled
        self.stage = "Starting…"
        self.percent = 0.0
        self.speed = None
        self.eta = None
        self.error = None
        self.path = None
        self.cancel = False
        self.proc = None

    def public(self):
        return {"state": self.state, "stage": self.stage, "percent": round(self.percent, 1),
                "speed": self.speed, "eta": self.eta, "error": self.error,
                "file": os.path.basename(self.path) if self.path else None,
                "folder": display_path(os.path.dirname(self.path)) if self.path else None}


def encoder_args(encoder, height):
    rates = [(4320, "80M"), (2160, "40M"), (1440, "18M"), (1080, "10M"), (720, "6M")]
    rate = next((r for h, r in rates if height >= h), "4M")
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    args = ["-c:v", encoder, "-b:v", rate, "-pix_fmt", "yuv420p"]
    if "videotoolbox" in encoder:
        args += ["-allow_sw", "1"]
    if encoder.startswith("hevc"):
        args += ["-tag:v", "hvc1"]
    return args


def make_compatible(job, path, duration, height):
    src = Path(path)
    out = src.with_suffix(".mp4")
    tmp = src.with_name(src.stem + ".converting.mp4")
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a:0?", *encoder_args(ENCODER, height),
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
           "-progress", "pipe:1", "-nostats", str(tmp)]
    job.stage = "Converting for QuickTime & iPhone…"
    job.speed = job.eta = None
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    job.proc = proc
    started = time.time()
    for line in proc.stdout:
        if job.cancel:
            proc.kill()
            break
        key, _, val = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and val.isdigit() and duration:
            frac = min(int(val) / 1e6 / duration, 1)
            job.percent = 92 + 7.5 * frac
            elapsed = time.time() - started
            job.eta = int(elapsed / frac - elapsed) if frac > 0.02 else None
            job.stage = f"Converting for QuickTime & iPhone… {frac * 100:.0f}%"
    proc.wait()
    err = proc.stderr.read().strip()
    if job.cancel:
        tmp.unlink(missing_ok=True)
        raise DownloadCancelled()
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Conversion failed: " + (err.splitlines()[-1] if err else "unknown error"))
    os.replace(tmp, out)
    if out != src:
        src.unlink(missing_ok=True)
    return str(out)


def run_download(job, req):
    url = req["url"]
    mode = req.get("mode", "video")
    folder = req.get("folder") or CONFIG["folder"]
    os.makedirs(folder, exist_ok=True)
    seen = []

    def hook(d):
        if job.cancel:
            raise DownloadCancelled()
        fn = d.get("filename") or ""
        if fn not in seen:
            seen.append(fn)
        idx = seen.index(fn)
        n = len((d.get("info_dict") or {}).get("requested_formats") or []) or 1
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            frac = (d.get("downloaded_bytes") or 0) / total if total else 0
            job.percent = min((idx + frac) / n, 1) * 90
            job.speed = d.get("speed")
            job.eta = d.get("eta")
            if mode == "audio":
                job.stage = "Downloading audio…"
            else:
                is_video = (d.get("info_dict") or {}).get("vcodec") not in (None, "none")
                job.stage = ("Downloading video…" if is_video else "Downloading audio…") if n > 1 else "Downloading…"

    def pp_hook(d):
        if d.get("status") == "started":
            name = d.get("postprocessor", "")
            job.speed = job.eta = None
            if name == "Merger":
                job.stage, job.percent = "Combining video and audio…", 91
            elif name == "ExtractAudio":
                job.stage, job.percent = "Converting to MP3…", 93

    opts = base_opts() | {"progress_hooks": [hook], "postprocessor_hooks": [pp_hook]}
    if mode == "audio":
        kbps = str(int(req.get("quality", 192)))
        opts |= {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(folder, "%(title)s.%(ext)s"),
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                "preferredquality": kbps}],
        }
    else:
        res = int(req["quality"])
        hdr = bool(req.get("hdr"))
        opts |= {
            "format": "bv*+ba/b",
            "format_sort": [f"res:{res}", "fps", "hdr:12" if hdr else "hdr:sdr",
                            "vcodec:h264", "acodec:aac"],
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(folder, f"%(title)s ({res_label(res)}).%(ext)s"),
        }

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info.get("_type") == "playlist":
                info = next(e for e in info["entries"] if e)
            downloads = info.get("requested_downloads") or []
            path = downloads[0].get("filepath") if downloads else ydl.prepare_filename(info)
        if mode == "audio":
            path = str(Path(path).with_suffix(".mp3")) if not path.endswith(".mp3") else path
        elif req.get("compat") and ENCODER and codec_name(info.get("vcodec")) not in ("H.264", "HEVC"):
            path = make_compatible(job, path, info.get("duration") or 0, int(req["quality"]))
        job.path = path
        job.percent, job.stage, job.state = 100, "Done", "done"
        job.speed = job.eta = None
    except DownloadCancelled:
        job.state, job.stage = "cancelled", "Cancelled"
        for f in seen:
            for leftover in (f, f + ".part", f + ".ytdl"):
                try:
                    if leftover and os.path.exists(leftover):
                        os.remove(leftover)
                except Exception:
                    pass
    except Exception as e:
        job.state, job.error = "error", friendly_error(e)


# --------------------------------------------------------------------------
# OS helpers: choose folder, reveal file
# --------------------------------------------------------------------------
def choose_folder(current):
    current = current if os.path.isdir(current) else str(Path.home())
    try:
        if SYSTEM == "Darwin":
            safe = current.replace('"', "")
            r = subprocess.run(["osascript", "-e", "activate", "-e",
                                f'POSIX path of (choose folder with prompt "Save downloads to:" '
                                f'default location (POSIX file "{safe}"))'],
                               capture_output=True, text=True)
        elif SYSTEM == "Windows":
            safe = current.replace("'", "''")
            ps = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$f=New-Object System.Windows.Forms.FolderBrowserDialog;"
                  f"$f.SelectedPath='{safe}';"
                  "if($f.ShowDialog() -eq 'OK'){$f.SelectedPath}")
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, text=True)
        else:
            if not shutil.which("zenity"):
                return None, True
            r = subprocess.run(["zenity", "--file-selection", "--directory",
                                f"--filename={current}/"], capture_output=True, text=True)
    except FileNotFoundError:
        return None, True
    path = r.stdout.strip()
    return (path.rstrip("/") or "/") if r.returncode == 0 and path else None, False


def reveal(path, open_file=False):
    if not path or not os.path.exists(path):
        return
    if SYSTEM == "Darwin":
        subprocess.Popen(["open", path] if open_file else ["open", "-R", path])
    elif SYSTEM == "Windows":
        if open_file:
            os.startfile(path)  # noqa
        else:
            subprocess.Popen(f'explorer /select,"{path}"')
    else:
        subprocess.Popen(["xdg-open", path if open_file else os.path.dirname(path)])


# --------------------------------------------------------------------------
# Web server
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj))

    def _host_ok(self):
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def _auth_ok(self):
        return self._host_ok() and self.headers.get("X-Token") == TOKEN

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "Forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            boot = {
                "token": TOKEN, "os": OS_NAME, "folder": CONFIG["folder"],
                "folderDisplay": display_path(CONFIG["folder"]),
                "encoder": ENCODER, "encoderLabel": ENCODER_LABEL.get(ENCODER, ""),
                "hasFfmpeg": bool(FFMPEG), "jsRuntime": JS_NAME, "hasEjs": HAS_EJS,
                "ytdlp": yt_dlp.version.__version__,
            }
            return self._send(200, PAGE.replace("__BOOT__", json.dumps(boot)), "text/html")
        if u.path == "/api/progress":
            if not self._auth_ok():
                return self._json(403, {"error": "Forbidden"})
            job = JOBS.get((parse_qs(u.query).get("id") or [""])[0])
            return self._json(200, job.public()) if job else self._json(404, {"error": "Unknown job"})
        self._send(404, "Not found", "text/plain")

    def do_POST(self):
        if not self._auth_ok():
            return self._json(403, {"error": "Forbidden"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._json(400, {"error": "Bad request"})
        path = urlparse(self.path).path

        if path == "/api/info":
            url = (body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            try:
                return self._json(200, fetch_info(url))
            except Exception as e:
                return self._json(400, {"error": friendly_error(e)})

        if path == "/api/download":
            job = Job()
            JOBS[job.id] = job
            threading.Thread(target=run_download, args=(job, body), daemon=True).start()
            return self._json(200, {"id": job.id})

        if path == "/api/cancel":
            job = JOBS.get(body.get("id"))
            if job:
                job.cancel = True
                if job.proc and job.proc.poll() is None:
                    job.proc.kill()
            return self._json(200, {"ok": True})

        if path == "/api/folder":
            if body.get("path"):
                chosen, unsupported = os.path.expanduser(body["path"]), False
                if not os.path.isdir(chosen):
                    return self._json(400, {"error": "That folder doesn't exist."})
            else:
                chosen, unsupported = choose_folder(CONFIG["folder"])
            if unsupported:
                return self._json(200, {"unsupported": True})
            if chosen:
                CONFIG["folder"] = chosen
                save_config(CONFIG)
            return self._json(200, {"folder": CONFIG["folder"],
                                    "folderDisplay": display_path(CONFIG["folder"])})

        if path in ("/api/reveal", "/api/open"):
            job = JOBS.get(body.get("id"))
            if job and job.path:
                reveal(job.path, open_file=(path == "/api/open"))
            return self._json(200, {"ok": True})

        self._json(404, {"error": "Not found"})


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Grab</title>
<style>
:root{
  --bg:#0c0d11; --panel:#15171d; --panel2:#1c1f27; --line:#272b35; --text:#eef0f4; --muted:#8a90a0;
  --accent:#5eead4; --ink:#042420; --danger:#ff7a7a; --warn:#f6c453;
  --shadow:0 1px 0 rgba(255,255,255,.03) inset, 0 20px 50px -20px rgba(0,0,0,.6);
}
@media (prefers-color-scheme: light){
  :root{--bg:#f3f4f7; --panel:#ffffff; --panel2:#f2f4f7; --line:#e2e5eb; --text:#12141a; --muted:#646b7a;
        --accent:#0d9488; --ink:#ffffff; --danger:#d63c3c; --warn:#b7791f;
        --shadow:0 20px 40px -24px rgba(20,30,50,.25)}
}
*{box-sizing:border-box}
html,body{margin:0}
body{background:var(--bg);color:var(--text);min-height:100vh;display:flex;justify-content:center;
  padding:56px 20px 40px;font:15px/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Inter,Roboto,sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{width:100%;max-width:700px}
header{display:flex;align-items:center;gap:12px;margin-bottom:26px}
.logo{width:38px;height:38px;border-radius:11px;background:var(--accent);color:var(--ink);display:grid;place-items:center}
h1{font-size:20px;margin:0;letter-spacing:-.015em}
.sub{color:var(--muted);font-size:13px}

.notice{display:flex;gap:10px;align-items:flex-start;background:color-mix(in srgb,var(--warn) 12%,var(--panel));
  border:1px solid color-mix(in srgb,var(--warn) 40%,var(--line));border-radius:12px;padding:12px 14px;margin-bottom:14px;font-size:13px}
.notice code{background:var(--panel2);padding:1px 6px;border-radius:5px;font-size:12px;user-select:all}
.notice b{display:block;margin-bottom:2px}

.input{display:flex;align-items:center;gap:8px;background:var(--panel);border:1px solid var(--line);
  border-radius:14px;padding:6px 6px 6px 14px;box-shadow:var(--shadow);transition:border-color .15s, box-shadow .15s}
.input:focus-within{border-color:var(--accent);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 18%,transparent)}
.input svg{color:var(--muted);flex-shrink:0}
.input input{flex:1;min-width:0;background:none;border:0;outline:0;color:var(--text);font:inherit;font-size:16px;padding:11px 2px}
.input input::placeholder{color:var(--muted)}

.btn{appearance:none;border:0;border-radius:10px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer;
  background:var(--panel2);color:var(--text);transition:transform .06s, background .15s, opacity .15s, filter .15s;white-space:nowrap}
.btn:hover{background:var(--line)}
.btn:active{transform:scale(.98)}
.btn.primary{background:var(--accent);color:var(--ink)}
.btn.primary:hover{filter:brightness(1.07)}
.btn.ghost{background:none;color:var(--muted)}
.btn.ghost:hover{color:var(--text);background:var(--panel2)}
.btn:disabled{opacity:.45;cursor:default;transform:none}
.btn.big{width:100%;padding:15px;font-size:16px;border-radius:12px;display:flex;align-items:center;justify-content:center;gap:8px}

.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;margin-top:16px;overflow:hidden;box-shadow:var(--shadow);
  animation:rise .25s ease}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.preview{display:flex;gap:16px;padding:16px}
.thumb{position:relative;width:210px;aspect-ratio:16/9;border-radius:11px;overflow:hidden;background:var(--panel2);flex-shrink:0}
.thumb img{width:100%;height:100%;object-fit:cover;display:block}
.dur{position:absolute;right:6px;bottom:6px;background:rgba(0,0,0,.78);color:#fff;font-size:12px;font-weight:600;padding:2px 6px;border-radius:5px;font-variant-numeric:tabular-nums}
.meta{min-width:0;display:flex;flex-direction:column;justify-content:center;gap:5px}
.title{font-weight:650;font-size:16.5px;line-height:1.3;letter-spacing:-.01em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.channel{color:var(--muted);font-size:13.5px}
.pill{display:inline-block;font-size:11.5px;color:var(--muted);background:var(--panel2);border-radius:6px;padding:2px 7px;margin-top:2px;width:max-content}

.section{padding:16px;border-top:1px solid var(--line)}
.seg{display:inline-flex;background:var(--panel2);border-radius:11px;padding:3px;gap:2px}
.seg button{border:0;background:none;color:var(--muted);font:inherit;font-weight:600;padding:8px 18px;border-radius:8px;cursor:pointer;display:flex;gap:7px;align-items:center}
.seg button.on{background:var(--panel);color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.25)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(142px,1fr));gap:8px;margin-top:14px}
.opt{position:relative;text-align:left;border:1.5px solid var(--line);background:var(--panel2);border-radius:12px;padding:11px 13px;cursor:pointer;
  color:var(--text);font:inherit;transition:border-color .12s, background .12s}
.opt:hover{border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}
.opt.on{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 11%,var(--panel2))}
.opt .q{font-size:19px;font-weight:700;letter-spacing:-.02em;display:flex;align-items:center;gap:6px}
.opt .d{color:var(--muted);font-size:12px;margin-top:1px}
.opt .s{color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
.tag{font-size:9.5px;font-weight:800;padding:2px 5px;border-radius:4px;letter-spacing:.04em;background:var(--accent);color:var(--ink)}
.tag.hdr{background:linear-gradient(90deg,#f6c453,#f08a5d);color:#2a1300}
.best{position:absolute;top:9px;right:10px;font-size:10px;font-weight:700;color:var(--accent);letter-spacing:.04em;text-transform:uppercase}

.settings{display:flex;flex-direction:column;gap:14px}
.row{display:flex;align-items:center;justify-content:space-between;gap:14px}
.row .l{min-width:0}
.row .t{font-weight:600;font-size:14px}
.hint{font-size:12.5px;color:var(--muted);margin-top:2px}
.path{font-size:13.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.switch{position:relative;width:42px;height:25px;flex-shrink:0;display:inline-block}
.switch input{opacity:0;width:0;height:0;position:absolute}
.slider{position:absolute;inset:0;background:var(--line);border-radius:99px;transition:.15s;cursor:pointer}
.slider:before{content:"";position:absolute;width:19px;height:19px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.15s;box-shadow:0 1px 2px rgba(0,0,0,.3)}
.switch input:checked + .slider{background:var(--accent)}
.switch input:checked + .slider:before{transform:translateX(17px)}
.switch input:disabled + .slider{opacity:.4;cursor:default}

.progress{height:8px;background:var(--panel2);border-radius:99px;overflow:hidden;margin-top:14px}
.bar{height:100%;width:0;background:var(--accent);border-radius:99px;transition:width .35s ease}
.bar.indeterminate{width:30%!important;animation:slide 1.2s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(340%)}}
.stats{display:flex;justify-content:space-between;font-size:13px;color:var(--muted);margin-top:9px;font-variant-numeric:tabular-nums}
.stage{font-weight:650;font-size:15px}

.done{display:flex;gap:14px;align-items:center}
.check{width:42px;height:42px;border-radius:50%;background:color-mix(in srgb,var(--accent) 18%,transparent);color:var(--accent);display:grid;place-items:center;flex-shrink:0;animation:pop .35s cubic-bezier(.2,1.6,.4,1)}
@keyframes pop{from{transform:scale(.4);opacity:0}to{transform:none;opacity:1}}
.file{font-size:13px;color:var(--muted);word-break:break-word}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.err{display:flex;gap:12px;align-items:flex-start;color:var(--danger)}
.err .m{color:var(--text);font-size:14px}

.skel{background:linear-gradient(90deg,var(--panel2) 0%,var(--line) 50%,var(--panel2) 100%);background-size:200% 100%;animation:sh 1.2s linear infinite;border-radius:8px}
@keyframes sh{from{background-position:200% 0}to{background-position:-200% 0}}
footer{margin-top:22px;text-align:center;color:var(--muted);font-size:12px}
kbd{font:inherit;font-size:11px;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 5px}
.hidden{display:none!important}
@media (max-width:580px){.preview{flex-direction:column}.thumb{width:100%}body{padding-top:28px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12"/><path d="m6 11 6 6 6-6"/><path d="M5 20h14"/></svg></div>
    <div><h1>Grab</h1><div class="sub">Paste a YouTube link, pick a quality, done.</div></div>
  </header>

  <div id="notices"></div>

  <form class="input" id="form" autocomplete="off">
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/></svg>
    <input id="url" type="text" placeholder="https://www.youtube.com/watch?v=…" spellcheck="false" autofocus>
    <button class="btn primary" id="go" type="submit">Paste</button>
  </form>

  <div id="main"></div>
  <footer>Tip: press <kbd>⌘V</kbd> / <kbd>Ctrl V</kbd> anywhere to paste a link · yt-dlp <span id="ver"></span></footer>
</div>

<script>
const BOOT = __BOOT__;
const $ = s => document.querySelector(s);
const main = $('#main'), input = $('#url'), go = $('#go');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const REVEAL = {mac:'Show in Finder', windows:'Show in Explorer', linux:'Open folder'}[BOOT.os];
$('#ver').textContent = BOOT.ytdlp;

let info = null, mode = 'video', vq = null, aq = 192, compat = false, hdr = false;
let folder = BOOT.folder, folderDisplay = BOOT.folderDisplay, jobId = null, poll = null, fetchSeq = 0;

async function api(path, body){
  const r = await fetch(path, {method: body ? 'POST' : 'GET',
    headers: {'Content-Type':'application/json', 'X-Token': BOOT.token},
    body: body ? JSON.stringify(body) : undefined});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'Something went wrong.');
  return j;
}

/* ---------- notices ---------- */
(function notices(){
  const n = [];
  if (!BOOT.hasFfmpeg) n.push(`<b>ffmpeg is missing</b>Run <code>python3 -m pip install imageio-ffmpeg</code>, then restart Grab.`);
  if (!BOOT.jsRuntime) n.push(`<b>Install Deno to unlock every quality</b>YouTube now needs it for HD and 4K streams. Run <code>${BOOT.os==='windows' ? 'winget install DenoLand.Deno' : BOOT.os==='mac' ? 'brew install deno' : 'curl -fsSL https://deno.land/install.sh | sh'}</code>${BOOT.os==='mac' ? ' (or <code>curl -fsSL https://deno.land/install.sh | sh</code> without Homebrew)' : ''}, then restart Grab.`);
  if (!BOOT.hasEjs) n.push(`<b>One more package needed</b>Run <code>python3 -m pip install -U "yt-dlp[default]"</code>, then restart Grab.`);
  $('#notices').innerHTML = n.map(x => `<div class="notice"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--warn)" stroke-width="2" stroke-linecap="round"><path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/></svg><div>${x}</div></div>`).join('');
})();

/* ---------- input ---------- */
const looksLikeUrl = s => /(youtube\.com|youtu\.be|^https?:\/\/)/i.test(s.trim());
function syncGo(){ go.textContent = input.value.trim() ? 'Fetch' : 'Paste'; }
input.addEventListener('input', syncGo);
input.addEventListener('paste', () => setTimeout(() => { syncGo(); if (looksLikeUrl(input.value)) fetchInfo(); }, 0));
$('#form').addEventListener('submit', async e => {
  e.preventDefault();
  if (!input.value.trim()){
    try { input.value = (await navigator.clipboard.readText()).trim(); syncGo(); } catch { input.focus(); return; }
  }
  if (input.value.trim()) fetchInfo();
});
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'v' && document.activeElement !== input
      && !(jobId && poll)) { input.value = ''; input.focus(); }
});

/* ---------- fetch ---------- */
async function fetchInfo(){
  const url = input.value.trim();
  if (!url) return;
  if (poll) return;
  const seq = ++fetchSeq;
  info = null;
  main.innerHTML = `<div class="card"><div class="preview">
      <div class="thumb skel"></div>
      <div class="meta" style="flex:1"><div class="skel" style="height:18px;width:85%"></div><div class="skel" style="height:18px;width:55%"></div><div class="skel" style="height:13px;width:30%;margin-top:4px"></div></div>
    </div><div class="section"><div class="skel" style="height:38px;width:190px"></div>
    <div class="grid">${'<div class="skel" style="height:64px"></div>'.repeat(4)}</div></div></div>`;
  go.disabled = true;
  try {
    const data = await api('/api/info', {url});
    if (seq !== fetchSeq) return;
    info = data;
    vq = info.qualities[0]?.res ?? null;
    hdr = false;
    if (!info.qualities.length) mode = 'audio';
    render();
  } catch (e) {
    if (seq !== fetchSeq) return;
    showError(e.message, fetchInfo);
  } finally { go.disabled = false; }
}

/* ---------- render options ---------- */
const fmtDur = s => { s = Math.round(s||0); const h = Math.floor(s/3600), m = Math.floor(s%3600/60), x = String(s%60).padStart(2,'0'); return h ? `${h}:${String(m).padStart(2,'0')}:${x}` : `${m}:${x}`; };
const AUDIO = [[320,'Best'],[256,'High'],[192,'Standard'],[128,'Smaller']];
const icon = {
  video:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="14" height="14" rx="3"/><path d="m16 10 6-3v10l-6-3"/></svg>',
  audio:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
  down:'<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12"/><path d="m6 11 6 6 6-6"/><path d="M5 20h14"/></svg>',
};

function previewHTML(){
  return `<div class="preview">
    <div class="thumb">${info.thumbnail ? `<img src="${esc(info.thumbnail)}" alt="">` : ''}${info.duration ? `<span class="dur">${fmtDur(info.duration)}</span>` : ''}</div>
    <div class="meta"><div class="title">${esc(info.title)}</div><div class="channel">${esc(info.channel)}</div>
    ${info.from_playlist ? '<span class="pill">Playlist link: showing the first video</span>' : ''}</div></div>`;
}

function render(){
  const q = info.qualities.find(x => x.res === vq);
  const isVideo = mode === 'video';
  const options = isVideo
    ? info.qualities.map((x,i) => `<button class="opt ${x.res===vq?'on':''}" data-v="${x.res}">
        ${i===0 ? '<span class="best">Best</span>' : ''}
        <div class="q">${x.label}${x.hdr ? '<span class="tag hdr">HDR</span>' : ''}</div>
        <div class="d">${x.res}p · ${x.fps} fps</div>
        <div class="s">${x.size ? '≈ ' + x.size : '&nbsp;'}</div></button>`).join('')
    : AUDIO.map(([k,l]) => `<button class="opt ${k===aq?'on':''}" data-a="${k}">
        <div class="q">${k}<span style="font-size:12px;font-weight:600;color:var(--muted)">kbps</span></div>
        <div class="d">${l}</div><div class="s">${info.audio_sizes[k] ? '≈ ' + info.audio_sizes[k] : '&nbsp;'}</div></button>`).join('');

  let compatRow = '';
  if (isVideo && q){
    if (q.native){
      compatRow = row('Plays everywhere', 'This quality comes as H.264, so it opens in QuickTime, Photos and on iPhone as is.', '');
    } else if (BOOT.encoder){
      compatRow = row('Convert for QuickTime & iPhone',
        `YouTube only offers ${q.codec} at ${q.label}. VLC and IINA play it fine. Turn this on to convert it after downloading (${esc(BOOT.encoderLabel)}).`,
        `<label class="switch"><input type="checkbox" id="compat" ${compat?'checked':''}><span class="slider"></span></label>`);
    } else {
      compatRow = row(`Saved as ${q.codec}`, 'Plays in VLC, IINA and most browsers. QuickTime may not open it.', '');
    }
  }
  const hdrRow = isVideo && q && q.hdr ? row('Download in HDR',
      'Brighter highlights on HDR screens. Leave off for normal screens; HDR can look washed out elsewhere.',
      `<label class="switch"><input type="checkbox" id="hdr" ${hdr?'checked':''}><span class="slider"></span></label>`) : '';

  const label = isVideo ? (q ? `Download ${q.label} video` : 'Download') : `Download MP3 · ${aq} kbps`;

  main.innerHTML = `<div class="card">${previewHTML()}
    <div class="section">
      <div class="seg">
        <button class="${isVideo?'on':''}" data-mode="video" ${info.qualities.length?'':'disabled'}>${icon.video}Video</button>
        <button class="${!isVideo?'on':''}" data-mode="audio">${icon.audio}Audio only</button>
      </div>
      <div class="grid">${options}</div>
    </div>
    <div class="section settings">
      ${row('Save to', `<span class="path" title="${esc(folder)}">${esc(folderDisplay)}</span>`, '<button class="btn" id="chg">Change</button>')}
      ${compatRow}${hdrRow}
    </div>
    <div class="section"><button class="btn primary big" id="dl">${icon.down}${label}</button></div>
  </div>`;

  main.querySelectorAll('[data-mode]').forEach(b => b.onclick = () => { mode = b.dataset.mode; render(); });
  main.querySelectorAll('[data-v]').forEach(b => b.onclick = () => { vq = +b.dataset.v; render(); });
  main.querySelectorAll('[data-a]').forEach(b => b.onclick = () => { aq = +b.dataset.a; render(); });
  $('#compat') && ($('#compat').onchange = e => compat = e.target.checked);
  $('#hdr') && ($('#hdr').onchange = e => hdr = e.target.checked);
  $('#chg').onclick = changeFolder;
  $('#dl').onclick = startDownload;
}
function row(title, hint, control){
  return `<div class="row"><div class="l"><div class="t">${title}</div><div class="hint">${hint}</div></div>${control}</div>`;
}

async function changeFolder(){
  try {
    let r = await api('/api/folder', {});
    if (r.unsupported){
      const p = prompt('Folder to save downloads in:', folder);
      if (!p) return;
      r = await api('/api/folder', {path: p});
    }
    folder = r.folder; folderDisplay = r.folderDisplay; render();
  } catch (e) { alert(e.message); }
}

/* ---------- download ---------- */
async function startDownload(){
  const q = info.qualities.find(x => x.res === vq);
  const body = mode === 'video'
    ? {url: info.url, mode, quality: vq, compat: compat && q && !q.native, hdr: hdr && q && q.hdr, folder}
    : {url: info.url, mode, quality: aq, folder};
  try {
    const {id} = await api('/api/download', body);
    jobId = id;
    renderProgress({stage:'Starting…', percent:0});
    poll = setInterval(tick, 400);
    input.disabled = go.disabled = true;
  } catch (e) { showError(e.message, render); }
}

const fmtSpeed = b => !b ? '' : b > 1048576 ? (b/1048576).toFixed(1) + ' MB/s' : (b/1024).toFixed(0) + ' KB/s';
const fmtEta = s => s == null ? '' : s < 60 ? `${Math.max(1,Math.round(s))}s left` : `${Math.floor(s/60)}m ${String(Math.round(s%60)).padStart(2,'0')}s left`;

function renderProgress(p){
  const what = mode === 'video' ? (info.qualities.find(x=>x.res===vq)?.label + ' video') : `MP3 · ${aq} kbps`;
  if (!$('#prog')){
    main.innerHTML = `<div class="card">${previewHTML()}<div class="section" id="prog">
      <div class="row"><div class="l"><div class="stage" id="stage"></div><div class="hint">${esc(what)} → ${esc(folderDisplay)}</div></div>
      <button class="btn ghost" id="cancel">Cancel</button></div>
      <div class="progress"><div class="bar" id="bar"></div></div>
      <div class="stats"><span id="pct"></span><span id="spd"></span></div></div></div>`;
    $('#cancel').onclick = () => { api('/api/cancel', {id: jobId}); $('#cancel').disabled = true; $('#stage').textContent = 'Cancelling…'; };
  }
  $('#stage').textContent = p.stage;
  const bar = $('#bar');
  const busy = /Combining|Converting to MP3/.test(p.stage);
  bar.classList.toggle('indeterminate', busy);
  bar.style.width = (busy ? 30 : p.percent) + '%';
  $('#pct').textContent = busy ? '' : Math.floor(p.percent) + '%';
  $('#spd').textContent = [fmtSpeed(p.speed), fmtEta(p.eta)].filter(Boolean).join(' · ');
}

async function tick(){
  let p;
  try { p = await api('/api/progress?id=' + jobId); } catch { return; }
  if (p.state === 'running') return renderProgress(p);
  clearInterval(poll); poll = null; input.disabled = go.disabled = false;
  if (p.state === 'done') renderDone(p);
  else if (p.state === 'cancelled') render();
  else showError(p.error, render);
}

function renderDone(p){
  main.innerHTML = `<div class="card">${previewHTML()}<div class="section">
    <div class="done"><div class="check"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5 10 17 19 7"/></svg></div>
      <div><div class="stage">Saved to ${esc(p.folder)}</div><div class="file">${esc(p.file)}</div></div></div>
    <div class="actions">
      <button class="btn primary" id="open">Open</button>
      <button class="btn" id="reveal">${REVEAL}</button>
      <span style="flex:1"></span>
      <button class="btn ghost" id="again">Other format</button>
      <button class="btn ghost" id="new">New link</button>
    </div></div></div>`;
  const id = jobId;
  $('#open').onclick = () => api('/api/open', {id});
  $('#reveal').onclick = () => api('/api/reveal', {id});
  $('#again').onclick = render;
  $('#new').onclick = () => { info = null; main.innerHTML = ''; input.value = ''; syncGo(); input.focus(); };
}

function showError(msg, retry){
  main.innerHTML = `<div class="card">${info ? previewHTML() : ''}<div class="section">
    <div class="err"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/></svg>
    <div><div class="stage" style="color:var(--danger)">That didn't work</div><div class="m">${esc(msg)}</div></div></div>
    <div class="actions"><button class="btn" id="retry">Try again</button></div></div></div>`;
  $('#retry').onclick = retry;
}
</script>
</body>
</html>
"""


def main():
    global PORT
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    PORT = server.server_address[1]
    url = f"http://127.0.0.1:{PORT}/"
    print("\n  Grab is running → " + url)
    print("  ffmpeg: " + ("found" if FFMPEG else "MISSING (pip install imageio-ffmpeg)"))
    print("  JavaScript runtime: " + (JS_NAME or "MISSING, install Deno for HD/4K"))
    print("  Converter: " + (ENCODER or "none"))
    print("\n  Keep this window open. Press Ctrl+C to quit.\n")
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Bye!")


if __name__ == "__main__":
    main()
