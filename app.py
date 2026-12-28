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
from services.discovery import discover_by_person, parse_urls_from_text
from services.downloader import download_instagram_item, download_youtube_item
from services.music import (
    CURATED_TAMIL_PICKS,
    analyze_beats,
    download_song_to_wav,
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

for d in (DATA_DIR, MEDIA_CACHE, AUDIO_CACHE, JOBS_DIR, STATIC_DIR):
    os.makedirs(d, exist_ok=True)

app = FastAPI(title="BeatCut Studio", version="1.0.0")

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
        job["logs"] = job["logs"][-160:]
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
                # Mark interrupted in-flight jobs cleanly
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
        beats_info: dict[str, Any] = {"tempo_bpm": 129.2, "duration": 29.97, "beat_count": 62, "drops": [4.32, 16.14, 17.04], "waveform": []}
        if os.path.exists(seed_src_beats):
            try:
                with open(seed_src_beats, "r") as f:
                    raw_b = json.load(f)
                beats_info["tempo_bpm"] = round(float(raw_b.get("tempo_bpm", 129.2)), 2)
                beats_info["duration"] = round(float(raw_b.get("duration", 29.97)), 2)
                beats_info["beat_count"] = len(raw_b.get("beat_times", []))
                beats_info["beat_times"] = raw_b.get("beat_times", [])
                wav_src = raw_b.get("audio_path")
                if wav_src and os.path.exists(wav_src):
                    full_b = analyze_beats(wav_src, os.path.join(jdir, "beats_cache.json"))
                    beats_info = full_b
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
            "settings": {"pacing": "dynamic", "grade": "cinematic", "pace_seconds": 10, "max_retries": 5},
            "items": [],
            "beats": beats_info,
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
    platforms: list[str] = Field(default_factory=lambda: ["instagram", "youtube"])
    max_items: int = Field(default=12, ge=2, le=24)


class ParseUrlsRequest(BaseModel):
    text: str


class CreateJobRequest(BaseModel):
    title: str = ""
    # Song selection: either direct preview_url, uploaded_audio_path, or song_query (auto-grab top match)
    song_query: str = ""
    song_preview_url: str = ""
    song_title: str = ""
    song_artist: str = ""
    song_album: str = ""
    song_artwork: str = ""
    uploaded_audio_path: str = ""
    # Sources: explicit URLs and/or person discovery
    urls: list[str] = Field(default_factory=list)
    person_name: str = ""
    platforms: list[str] = Field(default_factory=lambda: ["instagram", "youtube"])
    max_items: int = Field(default=12, ge=2, le=24)
    # Editing & resilience settings
    pacing: str = "dynamic"       # dynamic | fast | chill
    grade: str = "cinematic"      # cinematic | vibrant | natural
    pace_seconds: int = Field(default=10, ge=2, le=30)
    max_retries: int = Field(default=5, ge=1, le=8)


def _run_pipeline(job_id: str, req: CreateJobRequest) -> None:
    job = JOBS[job_id]
    jdir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(jdir, exist_ok=True)

    try:
        # 1. Resolve song audio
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
            song_meta = {
                "title": req.song_title,
                "artist": req.song_artist,
                "album": req.song_album,
                "artwork": req.song_artwork,
            }
            if not preview_url:
                query = req.song_query.strip() or "Kaavaalaa Anirudh"
                _log_job(job, "info", f"Searching Apple Music catalog for '{query}'...")
                matches = search_songs(query, country="IN", limit=5)
                if not matches:
                    raise RuntimeError(f"Could not find any audio preview for song '{query}'.")
                top = matches[0]
                preview_url = top["preview_url"]
                song_meta = {
                    "title": top["title"],
                    "artist": top["artist"],
                    "album": top["album"],
                    "artwork": top["artwork"],
                }
                _log_job(job, "ok", f"Selected track: {top['title']} — {top['artist']}")

            _update_job(job, song=song_meta)
            _log_job(job, "info", f"Downloading audio track ({song_meta['title']})...")
            wav_path = download_song_to_wav(preview_url, AUDIO_CACHE, song_meta["title"] or "song")

        # 2. Beat & drop analysis
        _update_job(job, stage="analyzing_beats", progress=15.0)
        _log_job(job, "info", "Running librosa HPSS percussive beat & drop detection...")
        beats_cache = os.path.join(jdir, "beats.json")
        beats_info = analyze_beats(wav_path, beats_cache)
        _update_job(job, beats=beats_info, progress=20.0)
        _log_job(
            job,
            "ok",
            f"Locked {beats_info['beat_count']} beats @ {beats_info['tempo_bpm']} BPM "
            f"({beats_info['duration']:.1f}s) · Drops at {[round(d, 2) for d in beats_info['drops']]}",
        )

        # 3. Collect media URLs (pasted URLs + optional person discovery)
        _update_job(job, stage="discovering", progress=22.0)
        raw_url_items = parse_urls_from_text("\n".join(req.urls)) if req.urls else []
        if req.person_name.strip():
            _log_job(
                job,
                "info",
                f"Discovering reels & videos for '{req.person_name.strip()}' on {', '.join(req.platforms)}...",
            )
            discovered = discover_by_person(req.person_name.strip(), platforms=req.platforms, max_items=req.max_items)
            existing_urls = {it["url"] for it in raw_url_items}
            added = 0
            for d in discovered:
                if d["url"] not in existing_urls:
                    raw_url_items.append(d)
                    existing_urls.add(d["url"])
                    added += 1
            _log_job(job, "ok", f"Discovered {added} media URLs for '{req.person_name.strip()}'")

        if not raw_url_items:
            raise RuntimeError("No Instagram or YouTube URLs found. Paste links or enter a person's name.")

        # Initialize per-item status table for live UI updates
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
        _update_job(job, items=item_states, stage="downloading_media", progress=25.0)

        # 4. Resilient media download with polite rate-limit pacing & retries
        downloaded_entries: list[tuple[str, str]] = []  # (file_path, source_id)
        total_items = len(item_states)
        uncached_ig_hits = 0

        for idx, st in enumerate(item_states):
            st["status"] = "downloading"
            st["detail"] = "Fetching..."
            _update_job(job, items=item_states)

            def _item_log(lvl: str, msg: str, _st: dict[str, Any] = st) -> None:
                _st["detail"] = msg
                if lvl == "ratelimit":
                    _st["status"] = "retrying"
                _log_job(job, lvl, f"[{_st['index']}/{total_items} {_st['id']}] {msg}")

            if st["platform"] == "instagram":
                res = download_instagram_item(
                    st["url"],
                    st["id"],
                    MEDIA_CACHE,
                    max_retries=req.max_retries,
                    on_log=_item_log,
                )
                if not res.get("cached"):
                    uncached_ig_hits += 1
            else:
                res = download_youtube_item(
                    st["url"],
                    st["id"],
                    MEDIA_CACHE,
                    max_retries=min(3, req.max_retries),
                    on_log=_item_log,
                )

            if res["files"]:
                st["status"] = "cached" if res.get("cached") else "downloaded"
                st["files"] = res["files"]
                st["detail"] = f"{'Cached' if res.get('cached') else 'Downloaded'} ({len(res['files'])} file{'s' if len(res['files']) > 1 else ''})"
                for fp in res["files"]:
                    downloaded_entries.append((fp, st["id"]))
            else:
                st["status"] = "failed"
                st["detail"] = res.get("error") or "Failed"
                _log_job(job, "warn", f"[{st['index']}/{total_items} {st['id']}] Skipped: {st['detail']}")

            dl_pct = 25.0 + ((idx + 1) / total_items) * 35.0
            _update_job(job, items=item_states, progress=round(dl_pct, 1))

            # Polite spacing between live Instagram API requests to prevent 429s
            if st["platform"] == "instagram" and not res.get("cached") and idx < total_items - 1:
                # Check if next item is also instagram and likely uncached
                next_st = item_states[idx + 1]
                if next_st["platform"] == "instagram":
                    _log_job(job, "info", f"Polite rate-limit cooldown ({req.pace_seconds}s) before next Instagram fetch...")
                    time.sleep(req.pace_seconds)

        if not downloaded_entries:
            raise RuntimeError(
                "None of the media URLs could be downloaded. "
                "Try Instagram Reel URLs or check rate-limit settings."
            )

        # 5. Analyze clips for motion, sharpness, brightness & letterbox crops
        _update_job(job, stage="analyzing_clips", progress=62.0)
        _log_job(job, "info", f"Inspecting {len(downloaded_entries)} downloaded media files with OpenCV...")
        analyzed_clips: list[dict[str, Any]] = []
        for idx, (fp, sid) in enumerate(downloaded_entries):
            meta = analyze_media_file(fp, source_id=sid)
            if meta:
                analyzed_clips.append(meta)
            an_pct = 62.0 + ((idx + 1) / len(downloaded_entries)) * 12.0
            _update_job(job, progress=round(an_pct, 1))

        if not analyzed_clips:
            raise RuntimeError("Downloaded files contained no decodable video or image frames.")

        # Keep at most 4 sharpest photos per carousel source so videos stay dominant
        videos = [c for c in analyzed_clips if c["type"] == "video"]
        photos_by_src: dict[str, list[dict[str, Any]]] = {}
        for c in analyzed_clips:
            if c["type"] == "image":
                photos_by_src.setdefault(c["source_id"], []).append(c)
        curated_photos: list[dict[str, Any]] = []
        for sid, plist in photos_by_src.items():
            plist.sort(key=lambda x: x.get("sharp", 0.0), reverse=True)
            curated_photos.extend(plist[:4])
        curated_clips = videos + curated_photos
        sources_used = len({c["source_id"] for c in curated_clips})

        _log_job(
            job,
            "ok",
            f"Curated {len(videos)} videos + {len(curated_photos)} photos across {sources_used} posts.",
        )

        # 6. Plan beat-locked timeline & render 1080x1920 vertical reel
        _update_job(job, stage="rendering", progress=75.0)
        timeline = plan_beat_timeline(curated_clips, beats_info, pacing=req.pacing)
        _log_job(job, "info", f"Planned {len(timeline)} beat-synced cuts ({req.pacing} pacing, {req.grade} grade).")

        out_video = os.path.join(jdir, "reel.mp4")
        out_sb = os.path.join(jdir, "storyboard.jpg")

        def _render_prog(pct: float, msg: str) -> None:
            overall = 75.0 + (pct / 100.0) * 24.0
            _update_job(job, progress=round(overall, 1))
            if int(pct) % 20 == 0 or pct >= 95:
                _log_job(job, "info", msg)

        render_res = render_reel(
            timeline=timeline,
            audio_wav=wav_path,
            out_video=out_video,
            out_storyboard=out_sb,
            grade=req.grade,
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


@app.get("/api/songs/search")
def api_search_songs(q: str = Query(..., min_length=1), limit: int = Query(8, ge=1, le=15)) -> dict[str, Any]:
    try:
        songs = search_songs(q, country="IN", limit=limit)
        return {"query": q, "results": songs}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Song search failed: {exc}")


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


@app.post("/api/parse-urls")
def api_parse_urls(req: ParseUrlsRequest) -> dict[str, Any]:
    items = parse_urls_from_text(req.text)
    return {"count": len(items), "items": items}


@app.post("/api/discover")
def api_discover(req: DiscoverRequest) -> dict[str, Any]:
    name = req.person_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Please enter a person's name or topic.")
    items = discover_by_person(name, platforms=req.platforms, max_items=req.max_items)
    return {"person_name": name, "count": len(items), "items": items}


@app.post("/api/jobs")
def api_create_job(req: CreateJobRequest) -> dict[str, Any]:
    if not req.urls and not req.person_name.strip():
        raise HTTPException(status_code=400, detail="Provide at least one reel/video URL or a person's name.")
    if not (req.song_preview_url.strip() or req.song_query.strip() or req.uploaded_audio_path.strip()):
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
        },
        "items": [],
        "beats": None,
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
