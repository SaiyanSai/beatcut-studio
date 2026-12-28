"""Music search, audio download, and librosa HPSS beat/drop detection."""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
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


def search_songs(query: str, country: str = "IN", limit: int = 8) -> list[dict[str, Any]]:
    """Search official tracks via Apple iTunes Search API (India + US fallback)."""
    q = query.strip()
    if not q:
        return []

    seen_ids: set[int] = set()
    results: list[dict[str, Any]] = []

    for region in (country, "US"):
        if len(results) >= limit:
            break
        params = urllib.parse.urlencode({
            "term": q,
            "entity": "song",
            "country": region,
            "limit": limit,
        })
        url = f"https://itunes.apple.com/search?{params}"
        raw = _http_get_with_retry(url)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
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
                "duration_ms": item.get("trackTimeMillis", 30000),
                "genre": item.get("primaryGenreName", ""),
                "region": region,
            })
            if len(results) >= limit:
                break
    return results


def download_song_to_wav(preview_url: str, cache_dir: str, track_label: str = "track") -> str:
    """Download an audio URL with retry/backoff and transcode to clean 44.1kHz stereo WAV."""
    os.makedirs(cache_dir, exist_ok=True)
    digest = hashlib.sha256(preview_url.encode("utf-8")).hexdigest()[:12]
    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in track_label.lower())[:28].strip("_") or "song"
    raw_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.m4a")
    wav_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.wav")

    if os.path.exists(wav_path) and os.path.getsize(wav_path) > 50_000:
        return wav_path

    data = _http_get_with_retry(preview_url, max_retries=4, timeout=30)
    with open(raw_path, "wb") as f:
        f.write(data)

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", raw_path,
        "-ar", "44100", "-ac", "2",
        wav_path,
    ]
    subprocess.run(cmd, check=True)
    return wav_path


def transcode_uploaded_audio(src_path: str, cache_dir: str, max_duration: float = 300.0) -> str:
    """Convert any user-uploaded MP3/WAV/M4A to clean stereo WAV (up to 5 minutes)."""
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
    Trim or seamlessly crossfade-loop a WAV track to match target_seconds (e.g. 0.5–5.0 minutes).
    """
    target_seconds = max(8.0, min(300.0, float(target_seconds)))
    y_dur = float(librosa.get_duration(path=wav_path))
    if abs(y_dur - target_seconds) <= 0.6:
        return wav_path

    os.makedirs(out_dir, exist_ok=True)
    out_wav = os.path.join(out_dir, f"track_{int(round(target_seconds))}s.wav")

    if y_dur >= target_seconds:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", wav_path,
                "-t", f"{target_seconds:.3f}",
                "-ar", "44100", "-ac", "2",
                out_wav,
            ],
            check=True,
        )
        return out_wav

    # Seamless crossfade loop when target_seconds > audio duration (e.g. 30s preview -> 1.5 min reel)
    fade_s = min(1.2, max(0.35, y_dur * 0.04))
    step = max(2.0, y_dur - fade_s)
    loops = max(2, int(np.ceil((target_seconds - fade_s) / step)) + 1)
    loops = min(loops, 12)

    inputs: list[str] = []
    for _ in range(loops):
        inputs.extend(["-i", wav_path])

    filters: list[str] = []
    prev_label = "0:a"
    for i in range(1, loops):
        out_label = f"xf{i}"
        filters.append(f"[{prev_label}][{i}:a]acrossfade=d={fade_s:.2f}:c1=tri:c2=tri[{out_label}]")
        prev_label = out_label
    filters.append(f"[{prev_label}]atrim=0:{target_seconds:.3f},asetpts=PTS-STARTPTS[aout]")

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", "[aout]",
        "-ar", "44100", "-ac", "2",
        out_wav,
    ]
    subprocess.run(cmd, check=True)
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

    # Detect top 3 well-separated musical drops / energy slams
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

    result = {
        "wav_path": wav_path,
        "duration": round(duration, 4),
        "tempo_bpm": round(tempo_val, 2),
        "beat_count": len(beat_times),
        "beat_times": [round(float(t), 4) for t in beat_times],
        "beat_strengths": [round(float(s), 4) for s in beat_strengths],
        "drops": drops,
        "waveform": waveform,
    }
    if cache_json:
        with open(cache_json, "w") as f:
            json.dump(result, f, indent=2)
    return result
