"""Video/image inspection: motion energy, sharpness, brightness, and letterbox auto-detection."""
from __future__ import annotations

import json
import os
import subprocess
from typing import Any

import cv2
import numpy as np

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}


def _probe_video(path: str) -> dict[str, Any]:
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ]
    out = subprocess.check_output(cmd, timeout=15).decode("utf-8", errors="ignore")
    info = json.loads(out)
    vstream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if not vstream:
        return {}
    w = int(vstream.get("width", 0))
    h = int(vstream.get("height", 0))
    dur = float(info.get("format", {}).get("duration", 0) or vstream.get("duration", 0) or 0)
    r_fps = vstream.get("avg_frame_rate", "30/1")
    try:
        num, den = r_fps.split("/")
        fps = float(num) / float(den) if float(den) else 30.0
    except Exception:
        fps = 30.0
    return {"width": w, "height": h, "duration": dur, "fps": fps}


def _estimate_letterbox_zoom(frame: np.ndarray) -> float:
    """Detect solid dark top/bottom letterbox bars and return a safe zoom factor to crop them out."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    row_means = np.mean(gray, axis=1)
    top = 0
    while top < h // 4 and row_means[top] < 16:
        top += 1
    bot = 0
    while bot < h // 4 and row_means[h - 1 - bot] < 16:
        bot += 1
    bar_frac = (top + bot) / max(1, h)
    if bar_frac > 0.10:
        return round(min(1.55, 1.0 / max(0.62, 1.0 - bar_frac - 0.02)), 2)
    return 1.0


def analyze_media_file(path: str, source_id: str) -> dict[str, Any] | None:
    """Analyze a single downloaded video or image file and return ranked clip start candidates."""
    if not os.path.exists(path) or os.path.getsize(path) < 10_000:
        return None
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)

    if ext in VIDEO_EXTS:
        try:
            meta = _probe_video(path)
        except Exception:
            return None
        if not meta or meta.get("duration", 0) < 0.8:
            return None

        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return None
        fps = cap.get(cv2.CAP_PROP_FPS) or meta["fps"] or 30.0
        dur = meta["duration"]
        # Sample up to 36 evenly-spaced moments across the video
        sample_count = min(36, max(8, int(dur * 2)))
        times = np.linspace(min(0.4, dur * 0.08), max(0.5, dur - 1.1), sample_count)

        samples = []
        prev_gray = None
        letterbox_zooms = []
        for t in times:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(t * fps)))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (144, 256))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            bright = float(np.mean(gray))
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            motion = float(np.mean(cv2.absdiff(gray, prev_gray))) if prev_gray is not None else 8.0
            prev_gray = gray
            if len(letterbox_zooms) < 6 and bright > 20:
                letterbox_zooms.append(_estimate_letterbox_zoom(small))
            samples.append({"t": round(float(t), 2), "motion": motion, "sharp": sharp, "bright": bright})
        cap.release()

        if not samples:
            return None

        valid = [s for s in samples if s["bright"] > 26 and s["sharp"] > 30]
        if not valid:
            valid = samples

        scored = []
        for s in valid:
            # Favor crisp, well-lit, energetic motion without extreme blur
            score = min(s["motion"], 32.0) * 1.4 + min(s["sharp"], 700.0) * 0.03 + min(s["bright"], 160.0) * 0.05
            scored.append((score, s["t"], s["motion"]))
        scored.sort(reverse=True)

        best_starts: list[float] = []
        for _, t, _ in scored:
            if all(abs(t - bt) >= 2.0 for bt in best_starts):
                best_starts.append(t)
            if len(best_starts) >= 3:
                break
        if not best_starts:
            best_starts = [round(dur * 0.25, 2)]

        avg_motion = float(np.mean([s["motion"] for s in valid]))
        crop_zoom = float(np.median(letterbox_zooms)) if letterbox_zooms else 1.0

        return {
            "path": path,
            "name": name,
            "source_id": source_id,
            "type": "video",
            "width": meta["width"],
            "height": meta["height"],
            "duration": round(dur, 2),
            "fps": round(fps, 2),
            "avg_motion": round(avg_motion, 2),
            "crop_zoom": crop_zoom,
            "best_starts": best_starts,
        }

    if ext in IMAGE_EXTS:
        img = cv2.imread(path)
        if img is None:
            return None
        h, w = img.shape[:2]
        gray = cv2.cvtColor(cv2.resize(img, (180, 240)), cv2.COLOR_BGR2GRAY)
        sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        bright = float(np.mean(gray))
        return {
            "path": path,
            "name": name,
            "source_id": source_id,
            "type": "image",
            "width": w,
            "height": h,
            "duration": 0.0,
            "avg_motion": 0.0,
            "sharp": round(sharp, 1),
            "bright": round(bright, 1),
            "crop_zoom": 1.0,
            "best_starts": [0.0],
        }

    return None
