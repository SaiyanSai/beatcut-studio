# BeatCut Studio

Automated beat-synced **9:16 vertical reel generator** (`1080×1920 @ 30 fps`). Give it any song name and either a list of Instagram/YouTube links or a person's name—BeatCut Studio grabs the audio, detects beats and musical drops with `librosa`, downloads media with polite rate-limit pacing and automatic retries, analyzes motion/sharpness with OpenCV, and renders a polished H.264/AAC vertical reel with a visual storyboard.

## Features

- **Song Search & Beat Tracking:** Searches Apple Music / iTunes previews (including quick-pick Tamil upbeat tracks) or accepts custom MP3/WAV/M4A uploads, then runs `librosa` HPSS percussive beat & drop detection.
- **Dual Media Discovery (Fresh Results Every Time):**
  - **Paste URLs:** Extracts Instagram Reels/Posts and YouTube Videos/Shorts (numbered lists supported).
  - **Find by Person:** Rotates across 16 Instagram & 8 YouTube query variations and tracks seen clip IDs per person (`data/discovery_history.json`) so every search returns **fresh, unseen clips** for new edits (with a one-tap **Reset Seen** option).
- **Automatic Same-Person Face Lock (`YuNet + SFace`):** Extracts face embeddings across all clips, finds the dominant person cluster, filters out clips showing a different person, and prioritizes timestamps where that person's face is clearly framed.
- **Free Cloud LLM Continuous Story Captions (English & Tanglish):** Give any sample caption and BeatCut Studio calls a free cloud LLM (keyless `text.pollinations.ai` out of the box, or your own free **Gemini**, **Groq**, or **OpenRouter** API key via the UI or env vars `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY`) to continue your exact prompt & vibe in English or natural **Tanglish** (Tamil written in English letters), lets you edit every line, and burns them cleanly onto the 1080×1920 video.
- **Reel Time Limit (Minutes) & Save to iPhone Photos:** Set target reel duration from `0.25` to `5.0` minutes (automatically trims or beat-crossfade-loops audio), exports iOS-native `avc1` H.264/AAC MP4, and includes one-tap **Save to Photos** using the Web Share API on iPhone Safari.
- **Rate-Limit Guard & YouTube Cookies Support:** Configurable polite cooldown between Instagram fetches, `Retry-After` handling, exponential backoff with jitter on HTTP `429`/`5xx`, local caching, optional `cookies.txt` upload for YouTube on cloud IPs, and automatic Instagram backfill if YouTube is rate-limited.
- **Frame-Accurate Beat-Synced Rendering:** Auto-crops letterboxes, pairs major musical drops with high-energy dance/action shots + warm flash transitions and beat-reactive zoom punches, turns photo carousels into 1-beat Ken Burns bursts, and masters audio at `-14 LUFS`.
- **Mobile-Optimized Studio UI:** Responsive darkroom NLE interface tuned for both desktop and iPhone 13 mini (`375×812` viewport, safe-area insets, bottom dock, and native 9:16 playback).

---

## Prerequisites

- **Python 3.10+**
- **FFmpeg** (available on `PATH`)
- **Node.js 18+** (recommended for `yt-dlp` YouTube extraction)

### Install FFmpeg

- **macOS (Homebrew):**
  ```bash
  brew install ffmpeg node
  ```
- **Ubuntu / Debian:**
  ```bash
  sudo apt-get update && sudo apt-get install -y ffmpeg nodejs
  ```
- **Windows (winget):**
  ```powershell
  winget install Gyan.FFmpeg OpenJS.NodeJS.LTS
  ```

---

## Quick Start

1. **Clone the repository:**
   ```bash
   git clone https://github.com/SaiyanSai/beatcut-studio.git
   cd beatcut-studio
   ```

2. **Create a virtual environment and install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Start the BeatCut Studio server:**
   ```bash
   python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
   ```

4. **Open in your browser:**
   Visit `http://localhost:8000` (or `http://<your-local-ip>:8000` on your phone on the same Wi-Fi).

---

## Access From Your Phone via HTTPS Tunnel + QR Code

Run the included tunnel launcher to expose BeatCut Studio over HTTPS and print a **scannable QR code** directly in your terminal (and save `data/tunnel_qr.png`):

```bash
python3 tunnel.py
```

- **Default provider (`serveo`):** Uses built-in `ssh` (`*.serveousercontent.com`) with a valid **Let's Encrypt wildcard TLS certificate** trusted natively by iOS Safari — avoiding `*.trycloudflare.com` certificate errors caused by mobile carriers/ISPs or quick-tunnel propagation delays. No extra binaries required.
- **Alternative providers:**
  ```bash
  python3 tunnel.py --provider cloudflared   # Cloudflare Quick Tunnel over HTTP/2
  python3 tunnel.py --provider localhost.run # SSH tunnel via *.lhr.life
  ```
- **Useful flags:** `--no-server` (if `uvicorn` is already running), `--no-invert` (for light-background terminals), `--port 8000`.

Point your iPhone / phone camera at the printed QR code to open BeatCut Studio immediately.

---

## Project Structure

```text
beatcut-studio/
├── app.py                  # FastAPI server, job queue, REST API & MP4 streaming
├── tunnel.py               # HTTPS tunnel launcher (Serveo/Cloudflare) with terminal & PNG QR code
├── requirements.txt        # Python dependencies
├── services/
│   ├── music.py            # Song search, audio transcoding & librosa HPSS beat/drop detection
│   ├── discovery.py        # URL parser & person-name Instagram/YouTube discovery
│   ├── downloader.py       # Rate-limit aware downloader (instasave API + yt-dlp) with cache
│   ├── analyzer.py         # ffprobe + OpenCV motion/sharpness/letterbox analysis
│   ├── identity.py         # YuNet + SFace automatic same-person face lock
│   ├── captions.py         # Free cloud LLM continuous story captions (English & Tanglish)
│   └── renderer.py         # Beat-synced 1080x1920 30fps renderer & storyboard generator
└── static/
    ├── index.html          # Semantic studio web UI
    ├── styles.css          # Responsive darkroom CSS (desktop + iPhone 13 mini)
    └── app.js              # Interactive frontend & live beat/drop waveform visualizer
```
