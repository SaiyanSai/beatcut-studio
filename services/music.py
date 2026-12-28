"""Music search (full-length tracks via JioSaavn + Apple Music fallback), download, and librosa HPSS beat/drop detection."""
from __future__ import annotations

import glob
import hashlib
import html
import json
import os
import random
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import librosa
import numpy as np

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

CURATED_TAMIL_PICKS = [
    {"query": "Kaavaalaa Anirudh", "label": "Kaavaalaa · Jailer"},
    {"query": "Arabic Kuthu Anirudh", "label": "Arabic Kuthu · Beast"},
    {"query": "Manasilaayo Anirudh", "label": "Manasilaayo · Vettaiyan"},
    {"query": "Vaathi Coming Anirudh", "label": "Vaathi Coming · Master"},
    {"query": "Tum Tum Thaman", "label": "Tum Tum · Enemy"},
    {"query": "Naa Ready Anirudh", "label": "Naa Ready · Leo"},
    {"query": "Jimikki Ponnu Thaman", "label": "Jimikki Ponnu · Varisu"},
    {"query": "Matta Yuvan Shankar Raja", "label": "Matta · GOAT"},
]


def _http_get_with_retry(url: str, max_retries: int = 4, timeout: int = 20) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504):
                ra = exc.headers.get("Retry-After") if exc.headers else None
                wait = int(ra) + 1 if (ra and ra.isdigit()) else (2.5 * (2 ** (attempt - 1)) + random.uniform(0.2, 1.0))
                time.sleep(min(wait, 30.0))
                continue
            raise
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * attempt)
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_err}")


def _search_jiosaavn_songs(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search full-length official tracks on JioSaavn (3-5 min studio tracks, strong Tamil/Indian & global catalog)."""
    params = urllib.parse.urlencode({
        "__call": "search.getResults",
        "_format": "json",
        "_marker": "0",
        "cc": "in",
        "ctx": "web6dot0",
        "includeMetaTags": "1",
        "p": "1",
        "n": str(max(limit, 8)),
        "q": query,
    })
    url = f"https://www.jiosaavn.com/api.php?{params}"
    try:
        raw = _http_get_with_retry(url, max_retries=2, timeout=10)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in data.get("results") or []:
        sid = str(item.get("id") or "").strip()
        perma = str(item.get("perma_url") or "").strip()
        if not sid or not perma or sid in seen_ids:
            continue
        seen_ids.add(sid)
        try:
            dur_s = int(float(item.get("duration") or 0))
        except (TypeError, ValueError):
            dur_s = 0
        title = html.unescape(str(item.get("song") or item.get("title") or "Unknown Track")).strip()
        artist = html.unescape(
            str(item.get("primary_artists") or item.get("singers") or item.get("music") or "Unknown Artist")
        ).strip()
        album = html.unescape(str(item.get("album") or "")).strip()
        artwork = str(item.get("image") or "").replace("150x150", "500x500").replace("50x50", "500x500")
        preview = str(item.get("media_preview_url") or "").strip()

        results.append({
            "track_id": f"js_{sid}",
            "title": title,
            "artist": artist,
            "album": album,
            "artwork": artwork,
            "preview_url": preview,
            "full_url": perma,
            "is_full": True,
            "source": "jiosaavn",
            "duration_ms": dur_s * 1000 if dur_s > 0 else 180000,
            "genre": str(item.get("language") or "").title(),
            "region": "IN",
        })
        if len(results) >= limit:
            break
    return results


def _search_itunes_songs(query: str, country: str = "IN", limit: int = 8) -> list[dict[str, Any]]:
    """Fallback search via Apple iTunes Search API (30s previews)."""
    seen_ids: set[int] = set()
    results: list[dict[str, Any]] = []
    for region in (country, "US"):
        if len(results) >= limit:
            break
        params = urllib.parse.urlencode({
            "term": query,
            "entity": "song",
            "country": region,
            "limit": limit,
        })
        url = f"https://itunes.apple.com/search?{params}"
        try:
            raw = _http_get_with_retry(url, max_retries=2, timeout=10)
            data = json.loads(raw.decode("utf-8", errors="ignore"))
        except Exception:
            continue
        for item in data.get("results", []):
            tid = item.get("trackId")
            preview = item.get("previewUrl")
            if not tid or not preview or tid in seen_ids:
                continue
            seen_ids.add(tid)
            artwork = (item.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
            results.append({
                "track_id": str(tid),
                "title": item.get("trackName", "Unknown Track"),
                "artist": item.get("artistName", "Unknown Artist"),
                "album": item.get("collectionName", ""),
                "artwork": artwork,
                "preview_url": preview,
                "full_url": "",
                "is_full": False,
                "source": "itunes",
                "duration_ms": 30000,
                "genre": item.get("primaryGenreName", ""),
                "region": region,
            })
            if len(results) >= limit:
                break
    return results


def search_songs(query: str, country: str = "IN", limit: int = 8) -> list[dict[str, Any]]:
    """Search full-length tracks on JioSaavn first, topping up with Apple iTunes if needed."""
    q = query.strip()
    if not q:
        return []

    results = _search_jiosaavn_songs(q, limit=limit)
    if len(results) < limit:
        existing_titles = {r["title"].lower() for r in results}
        for it in _search_itunes_songs(q, country=country, limit=limit):
            if it["title"].lower() not in existing_titles:
                results.append(it)
            if len(results) >= limit:
                break
    return results[:limit]


def _download_full_via_ytdlp(page_url: str, wav_path: str) -> bool:
    """Download a full-length track (e.g. JioSaavn perma_url) via yt-dlp and transcode to stereo WAV."""
    with tempfile.TemporaryDirectory() as td:
        out_tpl = os.path.join(td, "track.%(ext)s")
        cmd = [
            "yt-dlp",
            "-f", "bestaudio/best",
            "--no-playlist",
            "--no-warnings",
            "-o", out_tpl,
            page_url,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return False
        files = [p for p in glob.glob(os.path.join(td, "track.*")) if os.path.getsize(p) > 20_000]
        if not files:
            return False
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", files[0],
                "-ar", "44100", "-ac", "2",
                wav_path,
            ],
            check=True,
        )
        return os.path.exists(wav_path) and os.path.getsize(wav_path) > 50_000


def download_song_to_wav(
    preview_url: str,
    cache_dir: str,
    track_label: str = "track",
    full_url: str = "",
) -> str:
    """
    Download the full original song when available (JioSaavn full_url, or auto-upgrading a
    preview-only track by searching JioSaavn), then transcode to clean 44.1kHz stereo WAV.
    """
    os.makedirs(cache_dir, exist_ok=True)
    resolved_full = full_url.strip()

    # If the URL itself is a JioSaavn page URL, treat it as full_url
    if not resolved_full and "jiosaavn.com/song/" in (preview_url or ""):
        resolved_full = preview_url.strip()

    # Auto-upgrade preview-only selections to full JioSaavn studio track when possible
    if not resolved_full and track_label and track_label != "track":
        js_matches = _search_jiosaavn_songs(track_label, limit=1)
        if js_matches and js_matches[0].get("full_url"):
            resolved_full = js_matches[0]["full_url"]

    key_src = resolved_full or preview_url
    digest = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:12]
    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in track_label.lower())[:28].strip("_") or "song"
    wav_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.wav")

    if os.path.exists(wav_path) and os.path.getsize(wav_path) > 50_000:
        return wav_path

    # 1. Prefer full-length track download via yt-dlp (JioSaavn)
    if resolved_full:
        try:
            if _download_full_via_ytdlp(resolved_full, wav_path):
                return wav_path
        except Exception:
            pass

    # 2. Fallback to direct audio URL download (preview_url)
    if not preview_url:
        raise RuntimeError(f"Could not download audio for '{track_label}'.")

    raw_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.m4a")
    data = _http_get_with_retry(preview_url, max_retries=4, timeout=30)
    with open(raw_path, "wb") as f:
        f.write(data)

    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", raw_path,
            "-ar", "44100", "-ac", "2",
            wav_path,
        ],
        check=True,
    )
    return wav_path


def transcode_uploaded_audio(src_path: str, cache_dir: str, max_duration: float = 360.0) -> str:
    """Convert any user-uploaded MP3/WAV/M4A to clean stereo WAV (up to 6 minutes)."""
    os.makedirs(cache_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(src_path))[0]
    wav_path = os.path.join(cache_dir, f"{base}_norm.wav")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", src_path,
        "-t", f"{max_duration:.2f}",
        "-ar", "44100", "-ac", "2",
        wav_path,
    ]
    subprocess.run(cmd, check=True)
    return wav_path


def prepare_audio_for_duration(wav_path: str, target_seconds: float, out_dir: str) -> str:
    """
    Cap a WAV track to target_seconds without EVER looping or extending the original song.
    If the original song is shorter than target_seconds, it plays once at its natural length.
    """
    target_seconds = max(8.0, min(360.0, float(target_seconds)))
    y_dur = float(librosa.get_duration(path=wav_path))

    # Never extend or repeat/loop the original song
    if y_dur <= target_seconds + 0.6:
        return wav_path

    os.makedirs(out_dir, exist_ok=True)
    out_wav = os.path.join(out_dir, f"track_{int(round(target_seconds))}s.wav")
    fade_start = max(0.0, target_seconds - 1.2)
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", wav_path,
            "-t", f"{target_seconds:.3f}",
            "-af", f"afade=t=out:st={fade_start:.3f}:d=1.2",
            "-ar", "44100", "-ac", "2",
            out_wav,
        ],
        check=True,
    )
    return out_wav


def analyze_beats(wav_path: str, cache_json: str | None = None) -> dict[str, Any]:
    """Run librosa HPSS percussive beat tracking, RMS energy curve, and drop detection."""
    if cache_json and os.path.exists(cache_json):
        with open(cache_json, "r") as f:
            return json.load(f)

    y, sr = librosa.load(wav_path, sr=22050, mono=True)
    duration = float(librosa.get_duration(y=y, sr=sr))

    _, y_perc = librosa.effects.hpss(y)
    onset_env = librosa.onset.onset_strength(y=y_perc, sr=sr)
    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, units="frames")
    tempo_val = float(np.atleast_1d(tempo)[0])
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    beat_strengths = onset_env[np.clip(beat_frames, 0, len(onset_env) - 1)]

    # Compact 120-bin RMS waveform envelope for UI visualization
    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    rms_times = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop)
    bins = 120
    waveform = []
    max_rms = float(np.max(rms)) if len(rms) else 1.0
    max_rms = max(max_rms, 1e-6)
    for b in range(bins):
        t0 = (b / bins) * duration
        t1 = ((b + 1) / bins) * duration
        mask = (rms_times >= t0) & (rms_times < t1)
        val = float(np.mean(rms[mask])) / max_rms if np.any(mask) else 0.0
        waveform.append(round(val, 3))

    # Detect well-separated musical drops / energy slams
    drop_candidates: list[tuple[float, float, float]] = []
    for i in range(2, len(beat_times) - 2):
        t = float(beat_times[i])
        if t < 2.2 or t > duration - 3.0:
            continue
        bef_mask = (rms_times >= t - 1.8) & (rms_times < t)
        aft_mask = (rms_times >= t) & (rms_times < t + 2.2)
        before = float(np.mean(rms[bef_mask])) if np.any(bef_mask) else 0.0
        after = float(np.mean(rms[aft_mask])) if np.any(aft_mask) else 0.0
        jump = after - before
        bs = float(beat_strengths[i])
        score = jump * 100.0 + bs * 0.45
        drop_candidates.append((score, t, bs))

    drop_candidates.sort(reverse=True)
    max_drops = max(3, min(10, int(round(duration / 11.0))))
    drops: list[float] = []
    for sc, t, bs in drop_candidates:
        if all(abs(t - d) >= 4.0 for d in drops):
            drops.append(round(t, 4))
        if len(drops) >= max_drops:
            break
    drops.sort()

    info = {
        "duration": round(duration, 3),
        "tempo_bpm": round(tempo_val, 2),
        "beat_count": int(len(beat_times)),
        "beats": [round(float(t), 4) for t in beat_times],
        "beat_strengths": [round(float(s), 4) for s in beat_strengths],
        "drops": drops,
        "waveform": waveform,
    }
    if cache_json:
        with open(cache_json, "w") as f:
            json.dump(info, f, indent=2)
    return info
