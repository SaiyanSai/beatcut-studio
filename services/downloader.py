"""Resilient media downloader with rate-limit pacing, Retry-After handling, exponential backoff, and local cache."""
from __future__ import annotations

import base64
import glob
import json
import os
import random
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

INSTASAVE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Origin": "https://instasave.website",
    "Referer": "https://instasave.website/",
}


LogCallback = Callable[[str, str], None]


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8", errors="ignore"))
    except Exception:
        return {}


def _fetch_instasave_links(
    insta_url: str,
    max_retries: int = 5,
    base_backoff: float = 18.0,
    on_log: LogCallback | None = None,
) -> list[tuple[str, str]]:
    """POST to api.instasave.website/media with full 429/5xx retry + Retry-After + jitter backoff."""
    data = urllib.parse.urlencode({"url": insta_url, "lang": "en"}).encode("utf-8")

    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(
            "https://api.instasave.website/media",
            data=data,
            headers={**INSTASAVE_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="ignore")

            body_unesc = body.replace(r"\x20", " ").replace(r"\x22", '"')
            hrefs = re.findall(
                r'<a[^>]+href="(https://cdn\.instasave\.website/\?token=[^"]+)"',
                body_unesc,
            )
            results: list[tuple[str, str]] = []
            seen: set[str] = set()
            for href in hrefs:
                if href in seen:
                    continue
                seen.add(href)
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                payload = _decode_jwt_payload(qs.get("token", [""])[0])
                fname = payload.get("filename", "")
                ext = os.path.splitext(fname)[1].lower() or ".mp4"
                results.append((href, ext))

            if results:
                return results

            wait = min(base_backoff * attempt + random.uniform(1.0, 4.0), 75.0)
            if on_log:
                on_log("retry", f"Empty media payload on attempt {attempt}/{max_retries}; waiting {wait:.0f}s")
            time.sleep(wait)

        except urllib.error.HTTPError as exc:
            ra = exc.headers.get("Retry-After") if exc.headers else None
            if exc.code == 429:
                wait = int(ra) + 2 if (ra and ra.isdigit()) else min(base_backoff * attempt + random.uniform(2.0, 6.0), 90.0)
                if on_log:
                    on_log("ratelimit", f"HTTP 429 rate-limited (attempt {attempt}/{max_retries}) — backing off {wait:.0f}s")
                time.sleep(wait)
            elif exc.code in (500, 502, 503, 504):
                wait = min(8.0 * attempt + random.uniform(1.0, 3.0), 45.0)
                if on_log:
                    on_log("retry", f"Transient HTTP {exc.code} (attempt {attempt}/{max_retries}) — retrying in {wait:.0f}s")
                time.sleep(wait)
            else:
                if on_log:
                    on_log("error", f"HTTP {exc.code} for {insta_url}")
                if attempt == max_retries:
                    return []
                time.sleep(6.0 * attempt)
        except Exception as exc:
            wait = min(8.0 * attempt + random.uniform(1.0, 3.0), 40.0)
            if on_log:
                on_log("retry", f"Network error ({exc}) on attempt {attempt}/{max_retries} — retrying in {wait:.0f}s")
            time.sleep(wait)

    return []


def _download_binary(url: str, dest: str, max_retries: int = 4) -> int:
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, headers=INSTASAVE_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
                data = resp.read()
                f.write(data)
            if len(data) > 5_000:
                return len(data)
        except Exception:
            if attempt == max_retries:
                raise
            time.sleep(3.0 * attempt)
    return 0


def download_instagram_item(
    url: str,
    shortcode: str,
    cache_dir: str,
    max_retries: int = 5,
    on_log: LogCallback | None = None,
) -> dict[str, Any]:
    """Download an Instagram reel or carousel post, using cache if already downloaded."""
    os.makedirs(cache_dir, exist_ok=True)
    # Reuse any previously cached files for this shortcode (including from pragya_reel/raw!)
    cached = sorted(
        p for p in glob.glob(os.path.join(cache_dir, f"*_{shortcode}*"))
        if os.path.getsize(p) > 10_000
    )
    if not cached:
        # Also check pre-downloaded pragya_reel cache so re-runs of those URLs are instant
        legacy = sorted(
            p for p in glob.glob(f"/home/antigravity/pragya_reel/raw/*_{shortcode}*")
            if os.path.getsize(p) > 10_000
        )
        if legacy:
            cached = legacy

    if cached:
        if on_log:
            on_log("cache", f"Cache hit for {shortcode} ({len(cached)} file{'s' if len(cached) > 1 else ''})")
        return {"url": url, "platform": "instagram", "id": shortcode, "files": cached, "cached": True, "error": None}

    links = _fetch_instasave_links(url, max_retries=max_retries, on_log=on_log)
    if not links:
        return {"url": url, "platform": "instagram", "id": shortcode, "files": [], "cached": False, "error": "Failed after retries"}

    saved: list[str] = []
    # Cap carousel downloads to top 6 items to stay crisp and fast
    for j, (dl_url, ext) in enumerate(links[:8], 1):
        suffix = f"_{j:02d}" if len(links) > 1 else ""
        dest = os.path.join(cache_dir, f"ig_{shortcode}{suffix}{ext}")
        try:
            size = _download_binary(dl_url, dest)
            if size > 10_000:
                saved.append(dest)
        except Exception as exc:
            if on_log:
                on_log("warn", f"CDN download error for {shortcode} item {j}: {exc}")

    return {
        "url": url,
        "platform": "instagram",
        "id": shortcode,
        "files": saved,
        "cached": False,
        "error": None if saved else "CDN download failed",
    }


def download_youtube_item(
    url: str,
    video_id: str,
    cache_dir: str,
    max_retries: int = 3,
    on_log: LogCallback | None = None,
) -> dict[str, Any]:
    """Download a YouTube video/short with yt-dlp --js-runtimes node + retry + format fallback."""
    os.makedirs(cache_dir, exist_ok=True)
    cached = sorted(
        p for p in glob.glob(os.path.join(cache_dir, f"yt_{video_id}.*"))
        if os.path.getsize(p) > 50_000 and not p.endswith(".part")
    )
    if cached:
        if on_log:
            on_log("cache", f"Cache hit for YouTube {video_id}")
        return {"url": url, "platform": "youtube", "id": video_id, "files": cached, "cached": True, "error": None}

    out_tmpl = os.path.join(cache_dir, f"yt_{video_id}.%(ext)s")
    format_selectors = [
        "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]",
        "best[ext=mp4]/best",
    ]
    last_err = "Download failed"
    for attempt in range(1, max_retries + 1):
        fmt = format_selectors[min(attempt - 1, len(format_selectors) - 1)]
        cmd = [
            "yt-dlp",
            "--js-runtimes", "node",
            "-f", fmt,
            "--merge-output-format", "mp4",
            "--download-sections", "*0:00-0:45",
            "--no-playlist",
            "--retries", "2",
            "--fragment-retries", "2",
            "-o", out_tmpl,
            url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
            files = sorted(
                p for p in glob.glob(os.path.join(cache_dir, f"yt_{video_id}.*"))
                if os.path.getsize(p) > 50_000 and not p.endswith(".part")
            )
            if proc.returncode == 0 and files:
                return {"url": url, "platform": "youtube", "id": video_id, "files": files, "cached": False, "error": None}
            last_err = (proc.stderr or proc.stdout or "yt-dlp failed").strip().splitlines()[-1][:160]
            if on_log:
                on_log("retry", f"YouTube {video_id} attempt {attempt}/{max_retries} failed ({last_err})")
        except subprocess.TimeoutExpired:
            last_err = "Download timed out"
            if on_log:
                on_log("retry", f"YouTube {video_id} attempt {attempt}/{max_retries} timed out")
        time.sleep(3.0 * attempt)

    return {"url": url, "platform": "youtube", "id": video_id, "files": [], "cached": False, "error": last_err}
