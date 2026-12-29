# Grab

Grab is a small app for saving videos to your computer. Paste a link, choose a
quality (anything from 360p up to 4K or 8K, if the video has it) or choose
**Audio only** to get an MP3, and click **Download**.

It runs entirely on your own computer. No account, no ads, nothing sent anywhere
except to the video site itself.

---

## What it does

- Shows the video's thumbnail, title, channel and length as soon as you paste a link
- Lists **every quality the uploader provided**, with frame rate, HDR and estimated file size
- Saves **audio only as MP3**, at 128, 192, 256 or 320 kbps
- Can **convert 1440p/4K/8K videos** so they play in QuickTime, Photos and on iPhone
- Shows live progress, speed and time left, with a Cancel button
- Remembers your save folder; follows your system's light or dark mode

---

## How it works

Grab is a friendly front end for three free, open-source tools. Each one does
one job:

| Tool | Its job |
|---|---|
| **yt-dlp** | Finds the video's available streams and downloads them |
| **ffmpeg** | Joins video and audio together, converts audio to MP3, and re-encodes video when needed |
| **Deno** | Lets yt-dlp read YouTube's player code, which unlocks the HD and 4K streams |

What happens when you use it:

1. **You start Grab.** It starts a tiny private web server on your computer and opens
   it in your browser at an address like `http://127.0.0.1:52817`. Only your
   computer can open this address; nobody on the internet or your network can reach it.
2. **You paste a link.** yt-dlp looks up the video and the list of streams the site
   offers. Grab groups them by resolution and shows them as cards.
3. **You pick a quality and click Download.**
   - **Video:** high-quality videos are delivered as two separate streams, one
     with the picture and one with the sound. Grab downloads both and ffmpeg joins
     them into a single `.mp4` file. Joining doesn't re-encode, so no quality is lost.
   - **Audio only:** Grab downloads the best audio stream and ffmpeg converts it to MP3
     at the bitrate you chose.
4. **The file is saved** in your chosen folder (your Downloads folder by default),
   named after the video, for example `My Video (4K).mp4`.

### About 4K and QuickTime

Up to 1080p, YouTube offers video in **H.264**, a format every device plays.
At **1440p, 4K and 8K** it only offers **VP9** or **AV1**. These look just as good
and play fine in VLC, IINA and web browsers, but QuickTime and iPhone often can't
open them.

When you choose one of those qualities, Grab shows a **"Convert for QuickTime &
iPhone"** switch. Turn it on and, after downloading, ffmpeg re-encodes the video
into a format Apple devices play. On a Mac this uses Apple's hardware encoder, so
it's fast; on computers without a hardware encoder it can take a while for long
4K videos.

### HDR

If a video is available in HDR, you'll see an **HDR** badge and a **Download in HDR**
switch. Leave it off unless you have an HDR screen: HDR video often looks dull or
washed out on normal screens.

---

## Installation (step by step)

You only need to do this once. It takes about 10 minutes. You'll type a few
commands into a window called **Terminal** (Mac) or **PowerShell** (Windows):
copy each line, paste it in, and press **Enter**.

### On a Mac

**Step 1. Install Python**

1. Go to [python.org/downloads](https://www.python.org/downloads/) and click the
   yellow **Download Python** button.
2. Open the downloaded file and click through the installer with the default settings.
3. When it finishes, a Finder window opens. Double-click **Install Certificates.command**
   in it. (If you missed it: open **Applications → Python 3.x** and double-click it there.)
   This step prevents "certificate verify failed" errors later.

> Your Mac may already have an old Python 3.9 built in. Don't use that one: it's
> too old for Grab. Installing from python.org fixes this.

**Step 2. Open Terminal**

Press **⌘ Cmd + Space**, type **Terminal**, and press **Enter**.

Check that the new Python is the one in use:

```bash
python3 --version
```

It should say **3.10 or higher**. If it says 3.9, close Terminal, open it again and retry.

**Step 3. Install Deno**

Paste this and press Enter:

```bash
curl -fsSL https://deno.land/install.sh | sh
```

If it asks questions, press Enter to accept the defaults. Then **close Terminal and
open it again** so it finds Deno. (If you use Homebrew, `brew install deno` also works.)

**Step 4. Download Grab**

1. At the top of this page, click the green **Code** button, then **Download ZIP**.
2. Open your **Downloads** folder and double-click the ZIP to unzip it.
   You'll get a folder called `grab-main`.

**Step 5. Install Grab's components**

In Terminal, go into that folder and install what Grab needs:

```bash
cd ~/Downloads/grab-main
python3 -m pip install -r requirements.txt
```

You'll see a lot of text scroll by. It's done when it says **Successfully installed**.

### On Windows

**Step 1. Install Python**

1. Go to [python.org/downloads](https://www.python.org/downloads/) and click
   **Download Python**.
2. Run the installer. **On the first screen, tick "Add python.exe to PATH"**
   at the bottom. This is important. Then click **Install Now**.

**Step 2. Open PowerShell**

Click Start, type **PowerShell**, and press **Enter**. Check Python:

```powershell
python --version
```

It should say **3.10 or higher**.

**Step 3. Install Deno**

```powershell
winget install DenoLand.Deno
```

Then **close PowerShell and open it again**.

**Step 4. Download Grab**

Click the green **Code** button at the top of this page, then **Download ZIP**.
Right-click the ZIP in your Downloads folder and choose **Extract All**.

**Step 5. Install Grab's components**

```powershell
cd $HOME\Downloads\grab-main\grab-main
python -m pip install -r requirements.txt
```

(If that folder isn't found, try `cd $HOME\Downloads\grab-main`. Windows sometimes
nests the folder twice.)

---

## Using Grab

Every time you want to use it, open Terminal or PowerShell and run:

**Mac**
```bash
cd ~/Downloads/grab-main
python3 grab.py
```

**Windows**
```powershell
cd $HOME\Downloads\grab-main\grab-main
python grab.py
```

Your browser opens with Grab. Then:

1. **Paste a link** into the box (or press ⌘V / Ctrl+V anywhere on the page).
2. Choose **Video** or **Audio only**, and click the quality you want.
3. Optionally change **Save to**, or turn on **Convert for QuickTime & iPhone**.
4. Click **Download**. When it's done, click **Open** or **Show in Finder**.

**Keep the Terminal window open while you use Grab.** To quit, go back to it and
press **Ctrl + C**.

> Tip: if you move the `grab-main` folder somewhere else, change the `cd ...` line to
> match. On a Mac you can type `cd ` (with a space) and drag the folder into the
> Terminal window to fill in its location.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `command not found: pip` | On a Mac, use `python3 -m pip ...` instead of `pip ...` |
| `can't open file ... grab.py` | You're in the wrong folder. Run the `cd ...` line first |
| `CERTIFICATE_VERIFY_FAILED` | Mac: open **Applications → Python 3.x** and double-click **Install Certificates.command** |
| Yellow notice "Install Deno" | Do Step 3 again, then restart Terminal and Grab |
| Only low qualities appear, or downloads fail with error 403 | Update yt-dlp: `python3 -m pip install -U "yt-dlp[default]"` (Windows: `python -m pip ...`) |
| 4K file won't open in QuickTime | Turn on **Convert for QuickTime & iPhone** before downloading, or play it with VLC or IINA |

Video sites change often. If something stops working, updating yt-dlp (the
second-to-last row above) fixes it most of the time.

---

## Responsible use

Grab is a personal tool. Only download videos you own, that are in the public
domain or under a license that allows it (such as Creative Commons), or that you
otherwise have permission to save. Respect the terms of service of the sites you
use and the rights of creators. You are responsible for how you use this software.

## License

MIT, see [LICENSE](LICENSE). Grab is built on
[yt-dlp](https://github.com/yt-dlp/yt-dlp), [ffmpeg](https://ffmpeg.org) and
[Deno](https://deno.com), which have their own licenses.
