#!/usr/bin/env python3
"""BeatCut Studio — FastAPI backend for automated beat-synced vertical reel creation."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from services.analyzer import analyze_media_file
from services.captions import generate_story_captions, get_llm_status, save_llm_config
from services.discovery import (
    discover_by_person,
    discover_instagram_reels,
    parse_urls_from_text,
    reset_discovery_history,
)
from services.downloader import download_instagram_item, download_youtube_item
from services.identity import filter_same_person_clips
from services.music import (
    CURATED_TAMIL_PICKS,
    analyze_beats,
    download_song_to_wav,
    prepare_audio_for_duration,
    search_songs,
    transcode_uploaded_audio,
)
from services.renderer import plan_beat_timeline, render_reel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
MEDIA_CACHE = os.path.join(DATA_DIR, "media_cache")
AUDIO_CACHE = os.path.join(DATA_DIR, "audio_cache")
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
STATIC_DIR = os.path.join(BASE_DIR, "static")
YT_COOKIES_PATH = os.path.join(DATA_DIR, "yt_cookies.txt")

for d in (DATA_DIR, MEDIA_CACHE, AUDIO_CACHE, JOBS_DIR, STATIC_DIR):
    os.makedirs(d, exist_ok=True)

app = FastAPI(title="BeatCut Studio", version="1.2.0")

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _save_job(job: dict[str, Any]) -> None:
    jdir = os.path.join(JOBS_DIR, job["id"])
    os.makedirs(jdir, exist_ok=True)
    with open(os.path.join(jdir, "job.json"), "w") as f:
        json.dump(job, f, indent=2)


def _log_job(job: dict[str, Any], level: str, message: str) -> None:
    entry = {"ts": datetime.now(timezone.utc).strftime("%H:%M:%S"), "level": level, "msg": message}
    with JOBS_LOCK:
        job["logs"].append(entry)
        job["logs"] = job["logs"][-200:]
        _save_job(job)


def _update_job(job: dict[str, Any], **kwargs: Any) -> None:
    with JOBS_LOCK:
        job.update(kwargs)
        _save_job(job)


def _load_existing_jobs() -> None:
    """Load persisted jobs and seed the pre-rendered Pragya Nagra reel if present."""
    for entry in sorted(os.listdir(JOBS_DIR)):
        jfile = os.path.join(JOBS_DIR, entry, "job.json")
        if os.path.exists(jfile):
            try:
                with open(jfile, "r") as f:
                    job = json.load(f)
                if job.get("status") not in ("done", "error"):
                    job["status"] = "error"
                    job["error"] = "Interrupted when server restarted."
                JOBS[job["id"]] = job
            except Exception:
                pass

    seed_id = "pragya_kaavaalaa_demo"
    seed_src_vid = "/home/antigravity/pragya_reel/pragya_nagra_kaavaalaa_reel.mp4"
    seed_src_sb = "/home/antigravity/pragya_reel/final_verify_grid.jpg"
    seed_src_beats = "/home/antigravity/pragya_reel/audio/beats.json"
    if seed_id not in JOBS and os.path.exists(seed_src_vid):
        jdir = os.path.join(JOBS_DIR, seed_id)
        os.makedirs(jdir, exist_ok=True)
        out_vid = os.path.join(jdir, "reel.mp4")
        out_sb = os.path.join(jdir, "storyboard.jpg")
        shutil.copy2(seed_src_vid, out_vid)
        if os.path.exists(seed_src_sb):
            shutil.copy2(seed_src_sb, out_sb)
        beats_info: dict[str, Any] = {
            "tempo_bpm": 129.2,
            "duration": 29.97,
            "beat_count": 62,
            "drops": [4.32, 16.14, 17.04],
            "waveform": [],
        }
        if os.path.exists(seed_src_beats):
            try:
                with open(seed_src_beats, "r") as f:
                    raw_b = json.load(f)
                wav_src = raw_b.get("audio_path")
                if wav_src and os.path.exists(wav_src):
                    beats_info = analyze_beats(wav_src, os.path.join(jdir, "beats_cache.json"))
            except Exception:
                pass

        demo_job = {
            "id": seed_id,
            "title": "Pragya Nagra · Kaavaalaa Cut",
            "created_at": _now_iso(),
            "status": "done",
            "stage": "done",
            "progress": 100.0,
            "error": None,
            "song": {
                "title": "Kaavaalaa",
                "artist": "Anirudh Ravichander, Shilpa Rao & Arunraja Kamaraj",
                "album": "Jailer (Original Motion Picture Soundtrack)",
                "artwork": "",
            },
            "settings": {
                "pacing": "dynamic",
                "grade": "cinematic",
                "pace_seconds": 10,
                "max_retries": 5,
                "same_person_lock": True,
                "enable_captions": False,
            },
            "items": [],
            "beats": beats_info,
            "identity": None,
            "captions": [],
            "result": {
                "video_url": f"/api/jobs/{seed_id}/video",
                "storyboard_url": f"/api/jobs/{seed_id}/storyboard",
                "duration": 29.97,
                "cuts": 34,
                "size_mb": round(os.path.getsize(out_vid) / (1024 * 1024), 2),
                "sources_used": 17,
            },
            "logs": [
                {"ts": "00:00:00", "level": "info", "msg": "Pre-loaded studio cut: 17 Pragya Nagra posts synced to Kaavaalaa (129.2 BPM)."}
            ],
        }
        JOBS[seed_id] = demo_job
        _save_job(demo_job)


class DiscoverRequest(BaseModel):
    person_name: str
    platforms: list[str] = Field(default_factory=lambda: ["instagram"])
    max_items: int = Field(default=12, ge=2, le=24)
    exclude_ids: list[str] = Field(default_factory=list)
    fresh: bool = True


class ResetDiscoveryRequest(BaseModel):
    person_name: str = ""


class ParseUrlsRequest(BaseModel):
    text: str


class LLMConfigRequest(BaseModel):
    api_key: str = ""
    provider: str = ""


class GenerateCaptionsRequest(BaseModel):
    sample_caption: str
    person_name: str = ""
    song_title: str = ""
    language_mode: str = "auto"   # auto | tanglish | english
    variation: int = 0
    duration: float = 30.0
    time_limit_minutes: float | None = Field(default=None, ge=0.15, le=5.0)
    drops: list[float] = Field(default_factory=list)


class CreateJobRequest(BaseModel):
    title: str = ""
    song_query: str = ""
    song_preview_url: str = ""
    song_full_url: str = ""
    song_title: str = ""
    song_artist: str = ""
    song_album: str = ""
    song_artwork: str = ""
    uploaded_audio_path: str = ""
    urls: list[str] = Field(default_factory=list)
    person_name: str = ""
    platforms: list[str] = Field(default_factory=lambda: ["instagram", "youtube"])
    max_items: int = Field(default=12, ge=2, le=24)
    time_limit_minutes: float = Field(default=0.5, ge=0.15, le=5.0)
    pacing: str = "dynamic"
    grade: str = "cinematic"
    pace_seconds: int = Field(default=10, ge=2, le=30)
    max_retries: int = Field(default=5, ge=1, le=8)
    same_person_lock: bool = True
    face_threshold: float = Field(default=0.34, ge=0.20, le=0.60)
    enable_captions: bool = False
    sample_caption: str = ""
    caption_language: str = "auto"
    caption_style: str = "cinema"
    custom_captions: list[dict[str, Any]] = Field(default_factory=list)


def _run_pipeline(job_id: str, req: CreateJobRequest) -> None:
    job = JOBS[job_id]
    jdir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(jdir, exist_ok=True)
    cookies_file = YT_COOKIES_PATH if os.path.exists(YT_COOKIES_PATH) else None

    try:
        # 1. Resolve song audio (full original track via JioSaavn, or uploaded audio)
        _update_job(job, status="running", stage="fetching_song", progress=6.0)
        wav_path = ""
        if req.uploaded_audio_path and os.path.exists(req.uploaded_audio_path):
            _log_job(job, "info", f"Using uploaded audio: {os.path.basename(req.uploaded_audio_path)}")
            wav_path = transcode_uploaded_audio(req.uploaded_audio_path, AUDIO_CACHE)
            song_meta = {
                "title": req.song_title or os.path.splitext(os.path.basename(req.uploaded_audio_path))[0],
                "artist": req.song_artist or "Custom Audio Upload",
                "album": "",
                "artwork": "",
            }
        else:
            preview_url = req.song_preview_url.strip()
            full_url = req.song_full_url.strip()
            song_meta = {
                "title": req.song_title,
                "artist": req.song_artist,
                "album": req.song_album,
                "artwork": req.song_artwork,
            }
            if not full_url and not preview_url:
                query = req.song_query.strip() or "Kaavaalaa Anirudh"
                _log_job(job, "info", f"Searching full-length music catalog for '{query}'...")
                matches = search_songs(query, country="IN", limit=5)
                if not matches:
                    raise RuntimeError(f"Could not find any audio track for song '{query}'.")
                top = matches[0]
                preview_url = top.get("preview_url", "")
                full_url = top.get("full_url", "")
                song_meta = {
                    "title": top["title"],
                    "artist": top["artist"],
                    "album": top["album"],
                    "artwork": top["artwork"],
                }
                dur_s = int(round((top.get("duration_ms") or 0) / 1000))
                dur_lbl = f"{dur_s // 60}:{dur_s % 60:02d}" if dur_s else ""
                _log_job(job, "ok", f"Selected track: {top['title']} — {top['artist']}" + (f" ({dur_lbl})" if dur_lbl else ""))

            _update_job(job, song=song_meta)
            _log_job(job, "info", f"Downloading audio for '{song_meta['title'] or req.song_query.strip()}'...")
            wav_path, dl_note = download_song_to_wav(
                preview_url,
                AUDIO_CACHE,
                song_meta["title"] or req.song_query.strip() or "song",
                full_url=full_url,
                song_title=song_meta["title"] or req.song_query.strip(),
                song_album=song_meta["album"],
                song_artist=song_meta["artist"],
                cookies_file=cookies_file,
            )
            if dl_note:
                _log_job(job, "ok", dl_note)

        # Apply configured reel time limit (trim only — NEVER loop or extend the original song)
        target_seconds = round(float(req.time_limit_minutes) * 60.0, 2)
        wav_path = prepare_audio_for_duration(wav_path, target_seconds, jdir)
        _log_job(job, "info", f"Soundtrack ready (capped at {req.time_limit_minutes:g} min max, no looping/repeating).")

        # 2. Beat & drop analysis
        _update_job(job, stage="analyzing_beats", progress=14.0)
        _log_job(job, "info", "Running librosa HPSS percussive beat & drop detection...")
        beats_cache = os.path.join(jdir, "beats.json")
        beats_info = analyze_beats(wav_path, beats_cache)
        _update_job(job, beats=beats_info, progress=19.0)
        _log_job(
            job,
            "ok",
            f"Locked {beats_info['beat_count']} beats @ {beats_info['tempo_bpm']} BPM "
            f"({beats_info['duration']:.1f}s) · Drops at {[round(d, 2) for d in beats_info['drops']]}",
        )

        # 3. Collect media URLs (pasted URLs + optional person discovery)
        _update_job(job, stage="discovering", progress=21.0)
        raw_url_items = parse_urls_from_text("\n".join(req.urls)) if req.urls else []
        if req.person_name.strip():
            _log_job(
                job,
                "info",
                f"Discovering fresh unseen reels & videos for '{req.person_name.strip()}' on {', '.join(req.platforms)}...",
            )
            disc_res = discover_by_person(
                req.person_name.strip(),
                platforms=req.platforms,
                max_items=req.max_items,
                fresh=True,
            )
            discovered = disc_res.get("items", [])
            existing_urls = {it["url"] for it in raw_url_items}
            added = 0
            for d in discovered:
                if d["url"] not in existing_urls:
                    raw_url_items.append(d)
                    existing_urls.add(d["url"])
                    added += 1
            _log_job(job, "ok", f"Discovered {added} fresh media URLs for '{req.person_name.strip()}' ({disc_res.get('seen_total', 0)} tracked)")

        if not raw_url_items:
            raise RuntimeError("No Instagram or YouTube URLs found. Paste links or enter a person's name.")

        item_states = [
            {
                "index": i + 1,
                "url": it["url"],
                "platform": it["platform"],
                "id": it["id"],
                "title": it.get("title", it["id"]),
                "status": "queued",
                "files": [],
                "detail": "Queued",
            }
            for i, it in enumerate(raw_url_items)
        ]
        _update_job(job, items=item_states, stage="downloading_media", progress=24.0)

        # 4. Resilient media download with rate-limit pacing, retries, and YT->IG auto-backfill
        downloaded_entries: list[tuple[str, str]] = []
        yt_blocked_count = 0

        def _download_queue(queue_items: list[dict[str, Any]], start_pct: float, span_pct: float) -> None:
            nonlocal yt_blocked_count
            total = len(queue_items)
            for idx, st in enumerate(queue_items):
                st["status"] = "downloading"
                st["detail"] = "Fetching..."
                _update_job(job, items=item_states)

                def _item_log(lvl: str, msg: str, _st: dict[str, Any] = st) -> None:
                    _st["detail"] = msg
                    if lvl == "ratelimit":
                        _st["status"] = "retrying"
                    _log_job(job, lvl, f"[{_st['index']}/{len(item_states)} {_st['id']}] {msg}")

                if st["platform"] == "instagram":
                    res = download_instagram_item(
                        st["url"],
                        st["id"],
                        MEDIA_CACHE,
                        max_retries=req.max_retries,
                        on_log=_item_log,
                    )
                else:
                    # Skip remaining YT items quickly if first YT item already hit cloud IP 403 without cookies
                    if yt_blocked_count >= 1 and not cookies_file:
                        res = {
                            "files": [],
                            "cached": False,
                            "blocked": True,
                            "error": "Skipped (cloud IP YT blocked — upload cookies.txt in Settings)",
                        }
                    else:
                        res = download_youtube_item(
                            st["url"],
                            st["id"],
                            MEDIA_CACHE,
                            max_retries=min(2, req.max_retries),
                            cookies_path=cookies_file,
                            on_log=_item_log,
                        )
                        if res.get("blocked"):
                            yt_blocked_count += 1

                if res["files"]:
                    st["status"] = "cached" if res.get("cached") else "downloaded"
                    st["files"] = res["files"]
                    st["detail"] = f"{'Cached' if res.get('cached') else 'Downloaded'} ({len(res['files'])} file{'s' if len(res['files']) > 1 else ''})"
                    for fp in res["files"]:
                        downloaded_entries.append((fp, st["id"]))
                else:
                    st["status"] = "failed"
                    st["detail"] = res.get("error") or "Failed"
                    _log_job(job, "warn", f"[{st['index']}/{len(item_states)} {st['id']}] {st['detail']}")

                pct = start_pct + ((idx + 1) / max(1, total)) * span_pct
                _update_job(job, items=item_states, progress=round(pct, 1))

                if st["platform"] == "instagram" and not res.get("cached") and idx < total - 1:
                    next_st = queue_items[idx + 1]
                    if next_st["platform"] == "instagram":
                        _log_job(job, "info", f"Polite cooldown ({req.pace_seconds}s) before next Instagram fetch...")
                        time.sleep(req.pace_seconds)

        _download_queue(item_states, start_pct=24.0, span_pct=30.0)

        # Auto-backfill extra Instagram reels if YouTube failed on cloud IP during person discovery
        if yt_blocked_count > 0 and req.person_name.strip() and len(downloaded_entries) < 6:
            _log_job(
                job,
                "info",
                f"YouTube blocked on cloud IP — auto-backfilling fresh Instagram Reels for '{req.person_name.strip()}'...",
            )
            seen_ids = {it["id"] for it in item_states}
            extra_ig, _ = discover_instagram_reels(
                req.person_name.strip(),
                limit=max(8, req.max_items),
                exclude_ids=seen_ids,
            )
            seen_urls = {it["url"] for it in item_states}
            backfill_states = []
            for d in extra_ig:
                if d["url"] not in seen_urls and len(backfill_states) < 6:
                    seen_urls.add(d["url"])
                    new_st = {
                        "index": len(item_states) + 1,
                        "url": d["url"],
                        "platform": "instagram",
                        "id": d["id"],
                        "title": d["title"],
                        "status": "queued",
                        "files": [],
                        "detail": "IG backfill queued",
                    }
                    item_states.append(new_st)
                    backfill_states.append(new_st)
            if backfill_states:
                _update_job(job, items=item_states)
                _download_queue(backfill_states, start_pct=54.0, span_pct=8.0)

        if not downloaded_entries:
            hint = (
                " YouTube downloads on cloud IPs require uploading a YouTube cookies.txt file in Section 02 "
                "(or running BeatCut Studio locally). Instagram Reels work out-of-the-box."
                if yt_blocked_count > 0
                else ""
            )
            raise RuntimeError(f"No media files could be downloaded.{hint}")

        # 5. Analyze clips for motion, sharpness, brightness & letterbox crops
        _update_job(job, stage="analyzing_clips", progress=62.0)
        _log_job(job, "info", f"Inspecting {len(downloaded_entries)} downloaded media files with OpenCV...")
        analyzed_clips: list[dict[str, Any]] = []
        for idx, (fp, sid) in enumerate(downloaded_entries):
            meta = analyze_media_file(fp, source_id=sid)
            if meta:
                analyzed_clips.append(meta)
            an_pct = 62.0 + ((idx + 1) / len(downloaded_entries)) * 7.0
            _update_job(job, progress=round(an_pct, 1))

        if not analyzed_clips:
            raise RuntimeError("Downloaded files contained no decodable video or image frames.")

        # 6. Automatic Same-Person Face Verification (YuNet + SFace)
        identity_summary: dict[str, Any] | None = None
        if req.same_person_lock:
            _update_job(job, stage="verifying_identity", progress=70.0)
            _log_job(job, "info", f"Running YuNet + SFace same-person face verification (threshold {req.face_threshold:.2f})...")
            analyzed_clips, identity_summary = filter_same_person_clips(
                analyzed_clips,
                similarity_threshold=req.face_threshold,
                on_log=lambda lvl, msg: _log_job(job, lvl, msg),
            )
            # Annotate per-item status badges with face match info
            rejected_sids = {r["source_id"] for r in identity_summary.get("rejected_items", [])}
            kept_sids = {c["source_id"] for c in analyzed_clips}
            for st in item_states:
                if st["id"] in rejected_sids and st["id"] not in kept_sids:
                    st["status"] = "failed"
                    st["detail"] = "Filtered (different person)"
                elif st["id"] in kept_sids and st["status"] in ("downloaded", "cached"):
                    sims = [c.get("face_similarity") for c in analyzed_clips if c["source_id"] == st["id"] and c.get("face_similarity") is not None]
                    if sims:
                        st["detail"] = f"Face match {max(sims):.2f} ✓"
            _update_job(job, items=item_states, identity=identity_summary, progress=75.0)

        # Keep at most 4 sharpest photos per carousel source so videos stay dominant
        videos = [c for c in analyzed_clips if c["type"] == "video"]
        photos_by_src: dict[str, list[dict[str, Any]]] = {}
        for c in analyzed_clips:
            if c["type"] == "image":
                photos_by_src.setdefault(c["source_id"], []).append(c)
        curated_photos: list[dict[str, Any]] = []
        for sid, plist in photos_by_src.items():
            plist.sort(key=lambda x: (x.get("face_similarity") or 0.0, x.get("sharp", 0.0)), reverse=True)
            curated_photos.extend(plist[:4])
        curated_clips = videos + curated_photos
        sources_used = len({c["source_id"] for c in curated_clips})

        _log_job(
            job,
            "ok",
            f"Curated {len(videos)} videos + {len(curated_photos)} photos across {sources_used} verified posts.",
        )

        # 7. Prepare Continuous Story Captions (if enabled)
        story_captions: list[dict[str, Any]] = []
        if req.enable_captions:
            from services.captions import _compute_windows

            cleaned_custom = [c for c in (req.custom_captions or []) if (c.get("text") or "").strip()]
            if cleaned_custom:
                windows = _compute_windows(beats_info)
                # Spread custom captions evenly if count differs from default windows
                if len(cleaned_custom) <= len(windows):
                    for (ts, te, lbl), custom in zip(windows, cleaned_custom):
                        story_captions.append({
                            "start": ts,
                            "end": te,
                            "text": custom["text"].strip(),
                            "beat_label": custom.get("beat_label") or lbl,
                        })
                else:
                    dur = float((beats_info or {}).get("duration") or 30.0)
                    seg = max(1.5, (dur - 0.8) / len(cleaned_custom))
                    for idx, custom in enumerate(cleaned_custom):
                        ts = round(0.3 + idx * seg, 2)
                        te = round(min(dur - 0.35, ts + seg - 0.15), 2)
                        story_captions.append({
                            "start": ts,
                            "end": te,
                            "text": custom["text"].strip(),
                            "beat_label": custom.get("beat_label") or f"Part {idx + 1}",
                        })
                _update_job(job, captions=story_captions)
                _log_job(job, "ok", f"Prepared {len(story_captions)} custom story captions ({req.caption_style} style).")
            else:
                gen = generate_story_captions(
                    sample_caption=req.sample_caption,
                    beats_info=beats_info,
                    language_mode=req.caption_language,
                    allow_single_fallback=True,
                )
                story_captions = gen["captions"]
                _update_job(job, captions=story_captions)
                if gen.get("ok"):
                    _log_job(
                        job,
                        "ok",
                        f"Prepared {len(story_captions)} story captions via {gen.get('provider') or 'LLM'} ({req.caption_style} style).",
                    )
                else:
                    _log_job(
                        job,
                        "warn",
                        gen.get("notice") or "Cloud LLM unavailable — kept your sample caption only.",
                    )

        # 8. Plan beat-locked timeline & render 1080x1920 vertical reel
        _update_job(job, stage="rendering", progress=77.0)
        timeline = plan_beat_timeline(curated_clips, beats_info, pacing=req.pacing)
        _log_job(job, "info", f"Planned {len(timeline)} beat-synced cuts ({req.pacing} pacing, {req.grade} grade).")

        out_video = os.path.join(jdir, "reel.mp4")
        out_sb = os.path.join(jdir, "storyboard.jpg")

        def _render_prog(pct: float, msg: str) -> None:
            overall = 77.0 + (pct / 100.0) * 22.0
            _update_job(job, progress=round(overall, 1))
            if int(pct) % 20 == 0 or pct >= 95:
                _log_job(job, "info", msg)

        render_res = render_reel(
            timeline=timeline,
            audio_wav=wav_path,
            out_video=out_video,
            out_storyboard=out_sb,
            grade=req.grade,
            captions=story_captions if req.enable_captions else None,
            caption_style=req.caption_style,
            on_progress=_render_prog,
        )

        _update_job(
            job,
            status="done",
            stage="done",
            progress=100.0,
            timeline=timeline,
            result={
                "video_url": f"/api/jobs/{job_id}/video",
                "storyboard_url": f"/api/jobs/{job_id}/storyboard",
                "duration": render_res["duration"],
                "cuts": render_res["cuts"],
                "size_mb": render_res["size_mb"],
                "sources_used": sources_used,
                "captions_count": len(story_captions),
            },
        )
        _log_job(
            job,
            "ok",
            f"Render complete: {render_res['cuts']} cuts · {render_res['duration']}s · {render_res['size_mb']} MB",
        )

    except Exception as exc:
        _update_job(job, status="error", stage="error", error=str(exc))
        _log_job(job, "error", f"Pipeline failed: {exc}")


# ---------------- REST API Endpoints ---------------- #

@app.get("/api/curated-songs")
def api_curated_songs() -> dict[str, Any]:
    return {"picks": CURATED_TAMIL_PICKS}


class SongSearchRequest(BaseModel):
    q: str
    limit: int = Field(default=8, ge=1, le=15)


@app.get("/api/songs/search")
def api_search_songs(q: str = Query(..., min_length=1), limit: int = Query(8, ge=1, le=15)) -> dict[str, Any]:
    try:
        songs = search_songs(q, country="IN", limit=limit)
        return {"query": q, "results": songs}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Song search failed: {exc}")


@app.post("/api/songs/search/start")
def api_search_songs_start(req: SongSearchRequest) -> dict[str, Any]:
    q = req.q.strip()
    if not q:
        raise HTTPException(status_code=400, detail="Enter a song name to search.")
    task_id = _spawn_async_task(lambda: {"query": q, "results": search_songs(q, country="IN", limit=req.limit)})
    return {"task_id": task_id, "status": "running"}


@app.post("/api/songs/upload")
async def api_upload_song(file: UploadFile = File(...)) -> dict[str, Any]:
    ext = os.path.splitext(file.filename or "audio.mp3")[1].lower()
    if ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"):
        raise HTTPException(status_code=400, detail="Unsupported audio format. Upload MP3, WAV, M4A, AAC, OGG, or FLAC.")
    uid = uuid.uuid4().hex[:10]
    dest = os.path.join(AUDIO_CACHE, f"upload_{uid}{ext}")
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {
        "uploaded_audio_path": dest,
        "title": os.path.splitext(file.filename or "Custom Track")[0],
        "size_mb": round(os.path.getsize(dest) / (1024 * 1024), 2),
    }


@app.get("/api/youtube/status")
def api_youtube_status() -> dict[str, Any]:
    exists = os.path.exists(YT_COOKIES_PATH) and os.path.getsize(YT_COOKIES_PATH) > 40
    return {"has_cookies": exists}


@app.post("/api/youtube/cookies")
async def api_upload_youtube_cookies(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await file.read()
    if len(content) < 40 or len(content) > 2_000_000:
        raise HTTPException(status_code=400, detail="Invalid cookies.txt file size.")
    with open(YT_COOKIES_PATH, "wb") as f:
        f.write(content)
    return {"has_cookies": True, "bytes": len(content)}


@app.delete("/api/youtube/cookies")
def api_delete_youtube_cookies() -> dict[str, Any]:
    if os.path.exists(YT_COOKIES_PATH):
        os.remove(YT_COOKIES_PATH)
    return {"has_cookies": False}


@app.get("/api/llm/status")
def api_llm_status() -> dict[str, Any]:
    return get_llm_status()


@app.post("/api/llm/config")
def api_llm_config(req: LLMConfigRequest) -> dict[str, Any]:
    return save_llm_config(req.api_key, req.provider)


@app.delete("/api/llm/config")
def api_llm_config_delete() -> dict[str, Any]:
    return save_llm_config("", "")


ASYNC_TASKS: dict[str, dict[str, Any]] = {}
ASYNC_LOCK = threading.Lock()


def _spawn_async_task(fn, *args, **kwargs) -> str:
    task_id = uuid.uuid4().hex[:12]
    with ASYNC_LOCK:
        # Keep only the most recent 100 lightweight tasks in memory
        if len(ASYNC_TASKS) > 100:
            oldest = list(ASYNC_TASKS.keys())[:25]
            for k in oldest:
                ASYNC_TASKS.pop(k, None)
        ASYNC_TASKS[task_id] = {"status": "running", "result": None, "error": None}

    def _worker() -> None:
        try:
            res = fn(*args, **kwargs)
            with ASYNC_LOCK:
                ASYNC_TASKS[task_id] = {"status": "done", "result": res, "error": None}
        except Exception as exc:
            with ASYNC_LOCK:
                ASYNC_TASKS[task_id] = {"status": "error", "result": None, "error": str(exc)}

    threading.Thread(target=_worker, daemon=True).start()
    return task_id


@app.get("/api/tasks/{task_id}")
def api_get_async_task(task_id: str) -> dict[str, Any]:
    with ASYNC_LOCK:
        task = ASYNC_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found or expired.")
    return task


@app.post("/api/captions/generate")
def api_generate_captions(req: GenerateCaptionsRequest) -> dict[str, Any]:
    sample = req.sample_caption.strip()
    if not sample:
        raise HTTPException(status_code=400, detail="Please enter a sample caption first.")
    dur = round(float(req.time_limit_minutes) * 60.0, 2) if req.time_limit_minutes else req.duration
    beats_stub = {"duration": dur, "drops": req.drops}
    return generate_story_captions(
        sample_caption=sample,
        beats_info=beats_stub,
        person_name=req.person_name,
        song_title=req.song_title,
        language_mode=req.language_mode,
        variation=req.variation,
    )


@app.post("/api/captions/start")
def api_start_captions(req: GenerateCaptionsRequest) -> dict[str, Any]:
    sample = req.sample_caption.strip()
    if not sample:
        raise HTTPException(status_code=400, detail="Please enter a sample caption first.")
    dur = round(float(req.time_limit_minutes) * 60.0, 2) if req.time_limit_minutes else req.duration
    beats_stub = {"duration": dur, "drops": req.drops}
    task_id = _spawn_async_task(
        generate_story_captions,
        sample_caption=sample,
        beats_info=beats_stub,
        person_name=req.person_name,
        song_title=req.song_title,
        language_mode=req.language_mode,
        variation=req.variation,
    )
    return {"task_id": task_id, "status": "running"}


@app.post("/api/parse-urls")
def api_parse_urls(req: ParseUrlsRequest) -> dict[str, Any]:
    items = parse_urls_from_text(req.text)
    return {"count": len(items), "items": items}


def _do_discover(req: DiscoverRequest) -> dict[str, Any]:
    name = req.person_name.strip()
    res = discover_by_person(
        name,
        platforms=req.platforms,
        max_items=req.max_items,
        exclude_ids=req.exclude_ids,
        fresh=req.fresh,
    )
    return {
        "person_name": name,
        "count": len(res["items"]),
        "items": res["items"],
        "seen_total": res["seen_total"],
        "wrapped": res["wrapped"],
    }


@app.post("/api/discover")
def api_discover(req: DiscoverRequest) -> dict[str, Any]:
    if not req.person_name.strip():
        raise HTTPException(status_code=400, detail="Please enter a person's name or topic.")
    return _do_discover(req)


@app.post("/api/discover/start")
def api_discover_start(req: DiscoverRequest) -> dict[str, Any]:
    if not req.person_name.strip():
        raise HTTPException(status_code=400, detail="Please enter a person's name or topic.")
    task_id = _spawn_async_task(_do_discover, req)
    return {"task_id": task_id, "status": "running"}


@app.post("/api/discover/reset")
def api_discover_reset(req: ResetDiscoveryRequest) -> dict[str, Any]:
    return reset_discovery_history(req.person_name)


@app.post("/api/jobs")
def api_create_job(req: CreateJobRequest) -> dict[str, Any]:
    if not req.urls and not req.person_name.strip():
        raise HTTPException(status_code=400, detail="Provide at least one reel/video URL or a person's name.")
    if not (
        req.song_full_url.strip()
        or req.song_preview_url.strip()
        or req.song_query.strip()
        or req.uploaded_audio_path.strip()
    ):
        raise HTTPException(status_code=400, detail="Provide a song name, pick a search result, or upload audio.")

    job_id = f"reel_{uuid.uuid4().hex[:10]}"
    title = req.title.strip() or (
        f"{req.person_name.strip()} · {req.song_title or req.song_query or 'Beat Cut'}"
        if req.person_name.strip()
        else f"{req.song_title or req.song_query or 'Custom Reel'} Cut"
    )

    job = {
        "id": job_id,
        "title": title,
        "created_at": _now_iso(),
        "status": "queued",
        "stage": "queued",
        "progress": 2.0,
        "error": None,
        "song": {
            "title": req.song_title or req.song_query,
            "artist": req.song_artist,
            "album": req.song_album,
            "artwork": req.song_artwork,
        },
        "settings": {
            "pacing": req.pacing,
            "grade": req.grade,
            "pace_seconds": req.pace_seconds,
            "max_retries": req.max_retries,
            "same_person_lock": req.same_person_lock,
            "enable_captions": req.enable_captions,
            "caption_style": req.caption_style,
        },
        "items": [],
        "beats": None,
        "identity": None,
        "captions": [],
        "result": None,
        "logs": [{"ts": datetime.now(timezone.utc).strftime("%H:%M:%S"), "level": "info", "msg": "Job created and queued."}],
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
        _save_job(job)

    t = threading.Thread(target=_run_pipeline, args=(job_id, req), daemon=True)
    t.start()
    return {"job_id": job_id, "job": job}


@app.get("/api/jobs")
def api_list_jobs() -> dict[str, Any]:
    with JOBS_LOCK:
        ordered = sorted(JOBS.values(), key=lambda j: j.get("created_at", ""), reverse=True)
    return {"jobs": ordered}


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/api/jobs/{job_id}/video")
def api_get_video(job_id: str) -> FileResponse:
    path = os.path.join(JOBS_DIR, job_id, "reel.mp4")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Rendered reel not found")
    return FileResponse(path, media_type="video/mp4", filename=f"{job_id}.mp4")


@app.get("/api/jobs/{job_id}/storyboard")
def api_get_storyboard(job_id: str) -> FileResponse:
    path = os.path.join(JOBS_DIR, job_id, "storyboard.jpg")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Storyboard not found")
    return FileResponse(path, media_type="image/jpeg")


@app.delete("/api/jobs/{job_id}")
def api_delete_job(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        if job_id not in JOBS:
            raise HTTPException(status_code=404, detail="Job not found")
        JOBS.pop(job_id, None)
    jdir = os.path.join(JOBS_DIR, job_id)
    if os.path.exists(jdir):
        shutil.rmtree(jdir, ignore_errors=True)
    return {"deleted": job_id}


_load_existing_jobs()

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_root() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
