"""Music search (JioSaavn + Apple Music with caching/pacing), 429-proof multi-source verified download, and librosa beat detection."""
from __future__ import annotations

import difflib
import glob
import hashlib
import html
import json
import os
import random
import re
import subprocess
import tempfile
import threading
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

REMIX_KEYWORDS = ("remix", "mashup", "slowed", "reverb", "8d", "lofi", "lo-fi", "nightcore", "cover", "karaoke", "instrumental")

_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL_SEC = 300.0
_LAST_JS_REQ = 0.0


def _pace_jiosaavn(min_gap: float = 0.9) -> None:
    """Prevent rapid bursts to jiosaavn.com that trigger HTTP 429."""
    global _LAST_JS_REQ
    with _CACHE_LOCK:
        now = time.monotonic()
        wait = min_gap - (now - _LAST_JS_REQ)
        if wait > 0:
            time.sleep(wait)
        _LAST_JS_REQ = time.monotonic()


def _clean_music_label(text: str) -> str:
    """Strip soundtrack/EP/From boilerplate for clean title/album comparison."""
    s = html.unescape(text or "")
    s = re.sub(r"\((?:from|original motion picture|tamil|hindi|telugu|malayalam|single|ep)[^)]*\)", " ", s, flags=re.I)
    s = re.sub(r"-\s*(?:ep|single|original motion picture soundtrack)\b.*", " ", s, flags=re.I)
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s).lower()
    return re.sub(r"\s+", " ", s).strip()


def _phonetic_norm(text: str) -> str:
    """Collapse common Tamil/Indian English transliteration variants (th/d, aa/a, ee/i, oo/u)."""
    s = _clean_music_label(text)
    s = s.replace("th", "d").replace("dh", "d").replace("kh", "k").replace("gh", "g").replace("ph", "f")
    s = re.sub(r"aa+", "a", s)
    s = re.sub(r"ee+", "i", s)
    s = re.sub(r"oo+", "u", s)
    s = re.sub(r"([a-z])\1+", r"\1", s)
    return s


def _title_similarity(expected: str, candidate: str) -> float:
    a = _clean_music_label(expected)
    b = _clean_music_label(candidate)
    if not a or not b:
        return 0.0
    raw_sim = difflib.SequenceMatcher(None, a, b).ratio()
    phon_a = _phonetic_norm(expected)
    phon_b = _phonetic_norm(candidate)
    phon_sim = difflib.SequenceMatcher(None, phon_a, phon_b).ratio()
    # Also handle YouTube/SoundCloud titles like "Villadi Villan - Video Song | Rajapattai | Vikram"
    if phon_a and len(phon_a) >= 5 and phon_a in phon_b:
        return max(raw_sim, phon_sim, 0.88)
    return max(raw_sim, phon_sim)


def _token_overlap(a: str, b: str) -> float:
    ta = {t for t in _clean_music_label(a).split() if len(t) >= 3}
    tb = {t for t in _clean_music_label(b).split() if len(t) >= 3}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def _remix_penalty(expected: str, candidate: str) -> float:
    exp_l = (expected or "").lower()
    cand_l = (candidate or "").lower()
    for kw in REMIX_KEYWORDS:
        if kw in cand_l and kw not in exp_l:
            return 0.45
    return 0.0


def _http_get_with_retry(url: str, max_retries: int = 3, timeout: int = 12) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                ra = exc.headers.get("Retry-After") if exc.headers else None
                wait = int(ra) + 1 if (ra and ra.isdigit()) else (2.0 * (2 ** (attempt - 1)) + random.uniform(0.3, 1.0))
                time.sleep(min(wait, 14.0))
                continue
            raise
        except Exception as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(1.0 * attempt)
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_err}")


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    with _CACHE_LOCK:
        entry = _SEARCH_CACHE.get(key)
        if entry and (time.monotonic() - entry[0]) < _CACHE_TTL_SEC:
            return list(entry[1])
    return None


def _cache_put(key: str, rows: list[dict[str, Any]]) -> None:
    with _CACHE_LOCK:
        if len(_SEARCH_CACHE) > 200:
            _SEARCH_CACHE.clear()
        _SEARCH_CACHE[key] = (time.monotonic(), list(rows))


def _search_jiosaavn_songs(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search full-length official tracks on JioSaavn with TTL caching and polite pacing."""
    ckey = f"js:{query.strip().lower()}:{limit}"
    cached = _cache_get(ckey)
    if cached is not None:
        return cached

    _pace_jiosaavn(0.9)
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
        raw = _http_get_with_retry(url, max_retries=2, timeout=7)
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
    _cache_put(ckey, results)
    return results


def _search_itunes_songs(query: str, country: str = "IN", limit: int = 8) -> list[dict[str, Any]]:
    """Search Apple iTunes catalog with TTL caching (fast single-region primary, US fallback if empty)."""
    ckey = f"it:{country}:{query.strip().lower()}:{limit}"
    cached = _cache_get(ckey)
    if cached is not None:
        return cached

    seen_ids: set[int] = set()
    results: list[dict[str, Any]] = []
    for region in (country, "US"):
        if results and region != country:
            break
        params = urllib.parse.urlencode({
            "term": query,
            "entity": "song",
            "country": region,
            "limit": limit,
        })
        url = f"https://itunes.apple.com/search?{params}"
        try:
            raw = _http_get_with_retry(url, max_retries=2, timeout=7)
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
    _cache_put(ckey, results)
    return results


def find_verified_jiosaavn_match(
    title: str,
    album: str = "",
    artist: str = "",
) -> dict[str, Any] | None:
    """
    Find a STRICTLY verified full-length JioSaavn match for an iTunes track.
    Prevents fuzzy mismatches (e.g. 'Villathi Villain Mano & Malathi' matching unrelated 'Malathi').
    """
    clean_title = _clean_music_label(title)
    clean_album = _clean_music_label(album)
    if not clean_title:
        return None

    queries: list[str] = []
    if clean_album and clean_album != clean_title:
        queries.append(f"{clean_title} {clean_album}")
    queries.append(clean_title)

    best_score = 0.0
    best_match: dict[str, Any] | None = None

    for q in queries:
        candidates = _search_jiosaavn_songs(q, limit=6)
        for cand in candidates:
            t_sim = _title_similarity(title, cand["title"])
            alb_ov = _token_overlap(album, cand["album"]) if album else 0.0
            art_ov = _token_overlap(artist, cand["artist"]) if artist else 0.0

            if t_sim < 0.72 and not (t_sim >= 0.62 and (alb_ov >= 0.5 or art_ov >= 0.5)):
                continue

            score = t_sim * 2.0 + alb_ov * 0.6 + art_ov * 0.4 - _remix_penalty(title, cand["title"])
            if score > best_score:
                best_score = score
                best_match = cand
        if best_match and best_score >= 1.8:
            break

    return best_match


def search_songs(query: str, country: str = "IN", limit: int = 8) -> list[dict[str, Any]]:
    """Search JioSaavn (at most 1 request) + Apple iTunes (at most 1 request) cleanly without triggering 429."""
    q = query.strip()
    if not q:
        return []

    results = _search_jiosaavn_songs(q, limit=limit)
    if len(results) < limit:
        existing_norm = {_phonetic_norm(r["title"]) for r in results}
        itunes_rows = _search_itunes_songs(q, country=country, limit=limit)
        for it in itunes_rows:
            norm_t = _phonetic_norm(it["title"])
            if norm_t in existing_norm:
                continue
            existing_norm.add(norm_t)
            results.append(it)
            if len(results) >= limit:
                break
    return results[:limit]


def _transcode_to_wav(src_audio: str, wav_path: str) -> bool:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", src_audio,
            "-ar", "44100", "-ac", "2",
            wav_path,
        ],
        check=True,
    )
    return os.path.exists(wav_path) and os.path.getsize(wav_path) > 50_000


def _download_url_via_ytdlp(
    page_url: str,
    wav_path: str,
    cookies_file: str | None = None,
) -> tuple[bool, str]:
    """Download full-length audio via yt-dlp with 429 retry/backoff and transcode to stereo WAV."""
    if "jiosaavn.com" in page_url:
        _pace_jiosaavn(1.0)
    with tempfile.TemporaryDirectory() as td:
        out_tpl = os.path.join(td, "track.%(ext)s")
        cmd = [
            "yt-dlp",
            "-f", "bestaudio/best",
            "--no-playlist",
            "--no-warnings",
            "--retries", "3",
            "--retry-sleep", "http:exp=2:12",
            "-o", out_tpl,
        ]
        if cookies_file and os.path.exists(cookies_file) and ("youtube.com" in page_url or "youtu.be" in page_url):
            cmd.extend(["--cookies", cookies_file])
        if "youtube.com" in page_url or "youtu.be" in page_url:
            cmd.extend(["--js-runtimes", "node"])
        cmd.append(page_url)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=65)
        except Exception as exc:
            return False, str(exc)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            return False, err[-1][:160] if err else f"exit {proc.returncode}"
        files = [p for p in glob.glob(os.path.join(td, "track.*")) if os.path.getsize(p) > 20_000]
        if not files:
            return False, "no audio file produced"
        return _transcode_to_wav(files[0], wav_path), ""


def _search_and_download_ytdlp_fallback(
    search_prefix: str,
    source_name: str,
    song_title: str,
    song_album: str,
    song_artist: str,
    wav_path: str,
    cookies_file: str | None = None,
) -> tuple[bool, str]:
    """
    Search YouTube or SoundCloud via yt-dlp, pick ONLY a strictly verified matching full track
    (rejecting remixes/unrelated songs), and download it to wav_path.
    """
    clean_t = _clean_music_label(song_title)
    extra = _clean_music_label(song_album) or _clean_music_label(song_artist)
    if not clean_t:
        return False, ""
    q = f"{clean_t} {extra}".strip() if extra and extra != clean_t else clean_t
    if search_prefix == "ytsearch":
        q = f"{q} official audio"

    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
    ]
    if search_prefix == "ytsearch":
        cmd.extend(["--js-runtimes", "node"])
    cmd.append(f"{search_prefix}5:{q}")

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=18)
    except Exception:
        return False, ""
    if proc.returncode != 0 or not proc.stdout.strip():
        return False, ""

    best_score = 0.0
    best_entry: dict[str, Any] | None = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        cand_title = str(entry.get("title") or "")
        cand_url = str(entry.get("webpage_url") or entry.get("url") or "")
        dur = float(entry.get("duration") or 0)
        if not cand_url or (dur and (dur < 45 or dur > 420)):
            continue
        if search_prefix == "ytsearch" and not cand_url.startswith("http"):
            cand_url = f"https://www.youtube.com/watch?v={cand_url}"
            entry["webpage_url"] = cand_url

        t_sim = _title_similarity(song_title, cand_title)
        meta_txt = f"{cand_title} {entry.get('uploader') or ''} {entry.get('channel') or ''}"
        ctx_ov = max(_token_overlap(song_album, meta_txt), _token_overlap(song_artist, meta_txt))
        pen = _remix_penalty(song_title, cand_title)

        if t_sim < 0.65:
            continue
        score = t_sim * 2.0 + ctx_ov * 0.5 - pen
        if score > best_score:
            best_score = score
            best_entry = entry

    if not best_entry or best_score < 1.25:
        return False, ""

    target_url = str(best_entry.get("webpage_url") or best_entry.get("url"))
    ok, _ = _download_url_via_ytdlp(target_url, wav_path, cookies_file=cookies_file)
    if ok:
        dur_s = int(round(float(best_entry.get("duration") or 0)))
        dur_lbl = f" ({dur_s // 60}:{dur_s % 60:02d})" if dur_s else ""
        return True, f"Downloaded full track via {source_name}: {best_entry.get('title', song_title)}{dur_lbl}"
    return False, ""


def download_song_to_wav(
    preview_url: str,
    cache_dir: str,
    track_label: str = "track",
    full_url: str = "",
    song_title: str = "",
    song_album: str = "",
    song_artist: str = "",
    cookies_file: str | None = None,
) -> tuple[str, str]:
    """
    Download the exact selected song with 429-proof multi-source fallbacks:
      1. Verified JioSaavn full track (with 429 retry/backoff)
      2. Verified YouTube full audio (works great on residential localhost if JioSaavn 429s)
      3. Verified SoundCloud full track (works on both cloud & localhost if JioSaavn/YT fail)
      4. Direct preview URL (or verified Apple iTunes preview if saavncdn 429s)
    Never silently substitutes an unrelated song.
    """
    os.makedirs(cache_dir, exist_ok=True)
    title_ref = (song_title or track_label or "song").strip()
    resolved_full = full_url.strip()
    matched_note = ""

    if not resolved_full and "jiosaavn.com/song/" in (preview_url or ""):
        resolved_full = preview_url.strip()

    # If user picked a preview-only iTunes card, attempt strictly verified JioSaavn upgrade (1-2 paced calls)
    if not resolved_full and title_ref and title_ref != "track":
        verified = find_verified_jiosaavn_match(title_ref, song_album, song_artist)
        if verified and verified.get("full_url"):
            resolved_full = verified["full_url"]
            dur_s = int(round((verified.get("duration_ms") or 0) / 1000))
            matched_note = f"Matched full track: {verified['title']} — {verified['artist']} ({dur_s // 60}:{dur_s % 60:02d})"

    key_src = resolved_full or f"{title_ref}|{song_album}|{preview_url}"
    digest = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:12]
    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in title_ref.lower())[:28].strip("_") or "song"
    wav_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.wav")

    if os.path.exists(wav_path) and os.path.getsize(wav_path) > 50_000:
        return wav_path, matched_note or "Loaded exact cached track"

    errors: list[str] = []

    # 1. Verified JioSaavn full-length track
    if resolved_full:
        ok, err = _download_url_via_ytdlp(resolved_full, wav_path)
        if ok:
            return wav_path, matched_note or "Downloaded full studio track (JioSaavn)"
        if err:
            errors.append(f"JioSaavn: {err}")

    # 2. Verified YouTube full-length audio fallback (great on localhost residential IPs when JioSaavn 429s)
    ok_yt, note_yt = _search_and_download_ytdlp_fallback(
        "ytsearch", "YouTube Audio", title_ref, song_album, song_artist, wav_path, cookies_file=cookies_file
    )
    if ok_yt:
        return wav_path, note_yt

    # 3. Verified SoundCloud full-length audio fallback (works on both cloud & localhost with zero 429)
    ok_sc, note_sc = _search_and_download_ytdlp_fallback(
        "scsearch", "SoundCloud", title_ref, song_album, song_artist, wav_path
    )
    if ok_sc:
        return wav_path, note_sc

    # 4. Direct preview_url fallback (if saavncdn returns 429, try verified Apple iTunes preview too)
    candidate_previews: list[str] = []
    if preview_url and preview_url.startswith("http") and "jiosaavn.com/song/" not in preview_url:
        candidate_previews.append(preview_url)

    # Add Apple iTunes preview backup in case saavncdn preview 429s
    if not any("apple.com" in u for u in candidate_previews):
        it_rows = _search_itunes_songs(f"{title_ref} {_clean_music_label(song_album)}".strip(), limit=3)
        for it in it_rows:
            if _title_similarity(title_ref, it["title"]) >= 0.72 and it.get("preview_url"):
                candidate_previews.append(it["preview_url"])
                break

    for p_url in candidate_previews:
        try:
            raw_path = os.path.join(cache_dir, f"{safe_slug}_{digest}.m4a")
            data = _http_get_with_retry(p_url, max_retries=3, timeout=25)
            with open(raw_path, "wb") as f:
                f.write(data)
            if _transcode_to_wav(raw_path, wav_path):
                src_lbl = "Apple Music preview" if "apple.com" in p_url else "preview audio"
                return wav_path, f"Downloaded exact track via {src_lbl} (full-track sources rate-limited)"
        except Exception as exc:
            errors.append(f"preview: {exc}")

    detail = "; ".join(errors[:3]) if errors else "no audio source succeeded"
    raise RuntimeError(f"Could not download audio for '{title_ref}' ({detail}). You can also upload an MP3/M4A directly.")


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
