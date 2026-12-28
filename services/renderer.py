"""Frame-accurate 1080x1920 @ 30fps beat-synced vertical reel builder & renderer."""
from __future__ import annotations

import math
import os
import re
import subprocess
import textwrap
from typing import Any, Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
FPS = 30

ProgressCallback = Callable[[float, str], None]

FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]
FONT_REG_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = FONT_BOLD_CANDIDATES if bold else FONT_REG_CANDIDATES
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _sanitize_draw_text(text: str) -> str:
    """Strip astral emoji glyphs that lack outlines in system TTF fonts so frames never show tofu boxes."""
    cleaned = _EMOJI_STRIP_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _prebuild_caption_overlays(
    captions: list[dict[str, Any]] | None,
    caption_style: str = "cinema",
) -> list[dict[str, Any]]:
    """Pre-render each story caption into a crisp RGBA Pillow overlay once for ultra-fast compositing."""
    if not captions:
        return []

    if caption_style == "pop":
        font = _load_font(54, bold=True)
        wrap_chars = 22
    elif caption_style == "minimal":
        font = _load_font(42, bold=False)
        wrap_chars = 28
    else:
        # cinema
        font = _load_font(46, bold=True)
        wrap_chars = 26

    overlays: list[dict[str, Any]] = []
    for cap in captions:
        raw_text = (cap.get("text") or "").strip()
        draw_text = _sanitize_draw_text(raw_text)
        if not draw_text:
            continue
        if caption_style == "pop":
            draw_text = draw_text.upper()

        lines = textwrap.wrap(draw_text, width=wrap_chars)[:3]
        if not lines:
            continue

        # Measure multiline block
        dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        line_metrics = []
        max_w = 0
        total_h = 0
        line_gap = 12
        for ln in lines:
            bbox = dummy.textbbox((0, 0), ln, font=font, stroke_width=3 if caption_style == "pop" else 0)
            lw = bbox[2] - bbox[0]
            lh = bbox[3] - bbox[1]
            line_metrics.append((ln, lw, lh, bbox[1]))
            max_w = max(max_w, lw)
            total_h += lh
        total_h += line_gap * (len(lines) - 1)

        pad_x = 34 if caption_style != "pop" else 24
        pad_y = 22 if caption_style != "pop" else 18
        box_w = min(W - 80, max_w + pad_x * 2)
        box_h = total_h + pad_y * 2 + 12

        canvas = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)

        if caption_style == "cinema":
            draw.rounded_rectangle([(0, 0), (box_w - 1, box_h - 1)], radius=18, fill=(10, 10, 14, 152))
            draw.rounded_rectangle([(0, 0), (box_w - 1, box_h - 1)], radius=18, outline=(244, 241, 234, 42), width=2)
        elif caption_style == "minimal":
            draw.rounded_rectangle([(0, 0), (box_w - 1, box_h - 1)], radius=24, fill=(14, 14, 18, 132))
        elif caption_style == "pop":
            # Subtle warm cinema-amber accent underline bar
            bar_w = min(140, max(64, box_w // 4))
            bx = (box_w - bar_w) // 2
            draw.rounded_rectangle([(bx, box_h - 8), (bx + bar_w, box_h - 2)], radius=3, fill=(230, 162, 60, 235))

        cur_y = pad_y
        for ln, lw, lh, top_off in line_metrics:
            tx = (box_w - lw) // 2
            ty = cur_y - top_off
            if caption_style == "pop":
                draw.text((tx, ty + 3), ln, font=font, fill=(0, 0, 0, 190), stroke_width=4, stroke_fill=(0, 0, 0, 220))
                draw.text((tx, ty), ln, font=font, fill=(255, 252, 245, 255), stroke_width=3, stroke_fill=(12, 12, 16, 245))
            else:
                draw.text((tx, ty + 2), ln, font=font, fill=(0, 0, 0, 165))
                draw.text((tx, ty), ln, font=font, fill=(248, 246, 240, 255))
            cur_y += lh + line_gap

        rgba = np.array(canvas)
        bgr = rgba[:, :, [2, 1, 0]].astype(np.float32)
        alpha = (rgba[:, :, 3:4].astype(np.float32)) / 255.0

        overlays.append({
            "t_start": float(cap["t_start"]),
            "t_end": float(cap["t_end"]),
            "bgr": bgr,
            "alpha": alpha,
            "w": box_w,
            "h": box_h,
        })
    return overlays


def _composite_caption(frame_bgr: np.ndarray, t_sec: float, overlays: list[dict[str, Any]]) -> np.ndarray:
    """Alpha-blend active beat-timed caption safely at y=74% (above Instagram Reels bottom UI)."""
    if not overlays:
        return frame_bgr
    for ov in overlays:
        ts, te = ov["t_start"], ov["t_end"]
        if ts <= t_sec <= te:
            fade_in = min(1.0, (t_sec - ts) / 0.16)
            fade_out = min(1.0, (te - t_sec) / 0.14)
            opacity = max(0.0, min(fade_in, fade_out))
            if opacity <= 0.01:
                continue
            # Subtle upward slide-in (14px -> 0px) on entry
            slide_y = int(round((1.0 - fade_in) * 14.0))
            bw, bh = ov["w"], ov["h"]
            x1 = (W - bw) // 2
            y1 = int(H * 0.75) - bh // 2 + slide_y
            y1 = max(80, min(H - bh - 120, y1))
            roi = frame_bgr[y1 : y1 + bh, x1 : x1 + bw].astype(np.float32)
            a = ov["alpha"] * opacity
            blended = roi * (1.0 - a) + ov["bgr"] * a
            out = frame_bgr.copy()
            out[y1 : y1 + bh, x1 : x1 + bw] = np.clip(blended, 0, 255).astype(np.uint8)
            return out
    return frame_bgr


def _build_vignette_mask(w: int, h: int, strength: float = 0.20) -> np.ndarray:
    y, x = np.ogrid[:h, :w]
    cx, cy = w / 2.0, h / 2.0
    rx, ry = w * 0.62, h * 0.62
    dist2 = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
    mask = 1.0 - strength * np.clip((dist2 - 0.45) / 1.15, 0.0, 1.0)
    return mask.astype(np.float32)[:, :, None]


VIGNETTE = _build_vignette_mask(W, H, strength=0.20)


def _fit_cover_zoom(img: np.ndarray, zoom: float = 1.0, focus_y: float = 0.44) -> np.ndarray:
    ih, iw = img.shape[:2]
    target_aspect = W / H
    src_aspect = iw / ih

    if src_aspect > target_aspect:
        crop_h = ih / zoom
        crop_w = crop_h * target_aspect
    else:
        crop_w = iw / zoom
        crop_h = crop_w / target_aspect

    crop_w = min(crop_w, iw)
    crop_h = min(crop_h, ih)

    cx = iw / 2.0
    cy = ih * focus_y
    x1 = max(0.0, min(iw - crop_w, cx - crop_w / 2.0))
    y1 = max(0.0, min(ih - crop_h, cy - crop_h / 2.0))

    sx = W / crop_w
    sy = H / crop_h
    M = np.array([[sx, 0.0, -x1 * sx], [0.0, sy, -y1 * sy]], dtype=np.float32)
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101)


def _color_grade(
    frame_bgr: np.ndarray,
    grade: str = "cinematic",
    flash_alpha: float = 0.0,
    fade_mult: float = 1.0,
) -> np.ndarray:
    f = frame_bgr.astype(np.float32)
    if grade == "cinematic":
        f = (f - 128.0) * 1.05 + 128.0
        gray = 0.114 * f[:, :, 0:1] + 0.587 * f[:, :, 1:2] + 0.299 * f[:, :, 2:3]
        f = gray + (f - gray) * 1.08
        f *= VIGNETTE
    elif grade == "vibrant":
        f = (f - 128.0) * 1.08 + 128.0
        gray = 0.114 * f[:, :, 0:1] + 0.587 * f[:, :, 1:2] + 0.299 * f[:, :, 2:3]
        f = gray + (f - gray) * 1.18
        f *= VIGNETTE

    if flash_alpha > 0.001:
        warm_flash = np.array([235.0, 246.0, 255.0], dtype=np.float32)
        f = f * (1.0 - flash_alpha) + warm_flash * flash_alpha
    if fade_mult < 0.999:
        f *= fade_mult
    return np.clip(f, 0, 255).astype(np.uint8)


def _load_video_frames(path: str, src_start: float, n_frames: int) -> list[np.ndarray]:
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video: {path}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_src = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    src_dur = total_src / src_fps if src_fps > 0 else 10.0

    needed_dur = n_frames / FPS
    if src_start + needed_dur > src_dur - 0.05:
        src_start = max(0.0, src_dur - needed_dur - 0.1)

    start_frame = int(round(src_start * src_fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, start_frame - 1))

    needed_src = int(math.ceil(needed_dur * src_fps)) + 4
    buf: list[np.ndarray] = []
    cur_pos = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
    while cur_pos < start_frame:
        if not cap.grab():
            break
        cur_pos += 1

    for _ in range(needed_src):
        ok, frame = cap.read()
        if not ok or frame is None:
            break
        buf.append(frame)
    cap.release()

    if not buf:
        raise RuntimeError(f"No frames decoded from {path} at {src_start}s")

    out = []
    for k in range(n_frames):
        src_idx = min(int(round((k / FPS) * src_fps)), len(buf) - 1)
        out.append(buf[src_idx])
    return out


def plan_beat_timeline(
    analyzed_clips: list[dict[str, Any]],
    beats_info: dict[str, Any],
    pacing: str = "dynamic",
    target_duration: float | None = None,
) -> list[dict[str, Any]]:
    """Build a musically synced editorial timeline across all analyzed videos & photo carousels."""
    if not analyzed_clips:
        raise ValueError("No valid media clips available to build a reel.")

    total_dur = min(float(beats_info["duration"]), float(target_duration or beats_info["duration"]))
    raw_beats = [float(b) for b in beats_info.get("beat_times", []) if 0.4 < float(b) < total_dur - 0.4]
    drops = [float(d) for d in beats_info.get("drops", []) if 2.0 < float(d) < total_dur - 2.0]

    # Ensure we have a beat grid even for ambient songs
    if len(raw_beats) < 8:
        step = 60.0 / max(80.0, float(beats_info.get("tempo_bpm", 120.0)))
        raw_beats = [round(t, 4) for t in np.arange(step, total_dur - 0.4, step)]

    drop_set = set()
    for d in drops:
        nearest = min(raw_beats, key=lambda b: abs(b - d))
        drop_set.add(nearest)

    first_drop = min(drop_set) if drop_set else (raw_beats[min(4, len(raw_beats) - 1)])

    # Build beat cut boundaries based on pacing profile
    boundaries: list[tuple[float, str]] = [(0.0, "smooth")]
    i = 0
    while i < len(raw_beats):
        t = raw_beats[i]
        prev_t = boundaries[-1][0]
        if t - prev_t < 0.35:
            i += 1
            continue

        is_drop = t in drop_set
        if is_drop:
            boundaries.append((t, "drop"))
            # Hold major drop slightly longer (2-3 beats) for impact
            i += 2 if pacing == "fast" else 3
            continue

        if t < first_drop:
            # Intro build: slower lush cuts (3-4 beats)
            if t - prev_t >= 1.2:
                boundaries.append((t, "smooth"))
                i += 3
            else:
                i += 1
            continue

        if pacing == "fast":
            step_beats = 1 if (len(boundaries) % 3 == 0) else 2
        elif pacing == "chill":
            step_beats = 3 if (len(boundaries) % 2 == 0) else 2
        else:
            # Dynamic: crisp 2-beat groove with 1-beat bursts before/after drops and near finale
            near_finale = t > total_dur - 4.2
            burst_window = (len(boundaries) % 6 in (4, 5))
            step_beats = 1 if (near_finale or burst_window) else 2

        boundaries.append((t, "punch"))
        i += step_beats

    # Ensure clean closing cut
    if total_dur - boundaries[-1][0] < 0.75 and len(boundaries) > 2:
        boundaries.pop()

    # Separate videos (sorted by motion energy) and photos
    videos = [c for c in analyzed_clips if c["type"] == "video"]
    photos = [c for c in analyzed_clips if c["type"] == "image"]
    videos_by_energy = sorted(videos, key=lambda c: c.get("avg_motion", 0.0), reverse=True)
    videos_calm = list(reversed(videos_by_energy))

    # Track usage count per clip and per start index so we maximize variety across all sources
    use_counts: dict[str, int] = {c["path"]: 0 for c in analyzed_clips}
    photo_idx = 0
    last_source_id: str | None = None

    def pick_video(prefer_high_energy: bool) -> dict[str, Any]:
        nonlocal last_source_id
        pool = videos_by_energy if prefer_high_energy else videos_calm
        if not pool:
            return analyzed_clips[0]
        # Prefer least-used clip that isn't from the immediately previous source
        ranked = sorted(
            pool,
            key=lambda c: (
                use_counts[c["path"]],
                1 if c["source_id"] == last_source_id and len(pool) > 1 else 0,
            ),
        )
        chosen = ranked[0]
        use_counts[chosen["path"]] += 1
        last_source_id = chosen["source_id"]
        return chosen

    def pick_photo() -> dict[str, Any]:
        nonlocal photo_idx, last_source_id
        chosen = photos[photo_idx % len(photos)]
        photo_idx += 1
        use_counts[chosen["path"]] += 1
        last_source_id = chosen["source_id"]
        return chosen

    timeline: list[dict[str, Any]] = []
    for idx, (ts, style) in enumerate(boundaries):
        te = boundaries[idx + 1][0] if idx + 1 < len(boundaries) else total_dur
        seg_dur = te - ts
        is_last = idx == len(boundaries) - 1

        # Use dynamic photo bursts on crisp 1-beat cuts (<=0.58s) when photos exist
        if photos and seg_dur <= 0.58 and style != "drop" and (not videos or idx % 2 == 0):
            clip = pick_photo()
            cut_style = "photo_in" if (idx % 2 == 0) else "photo_out"
            src_start = 0.0
        elif videos:
            prefer_high = style == "drop" or (ts >= first_drop and not is_last)
            clip = pick_video(prefer_high_energy=prefer_high)
            starts = clip.get("best_starts") or [0.5]
            pick_n = max(0, use_counts[clip["path"]] - 1) % len(starts)
            src_start = float(starts[pick_n])
            cut_style = "smooth" if is_last else style
        else:
            clip = pick_photo()
            cut_style = "photo_in" if (idx % 2 == 0) else "photo_out"
            src_start = 0.0

        timeline.append({
            "index": idx + 1,
            "t_start": round(ts, 4),
            "t_end": round(te, 4),
            "duration": round(seg_dur, 4),
            "path": clip["path"],
            "name": clip["name"],
            "source_id": clip["source_id"],
            "type": clip["type"],
            "src_start": round(src_start, 2),
            "crop_zoom": float(clip.get("crop_zoom", 1.0)),
            "style": cut_style,
        })

    return timeline


def render_reel(
    timeline: list[dict[str, Any]],
    audio_wav: str,
    out_video: str,
    out_storyboard: str,
    grade: str = "cinematic",
    captions: list[dict[str, Any]] | None = None,
    caption_style: str = "cinema",
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Render the beat-synced 1080x1920 vertical reel, optional story captions, and visual storyboard JPEG."""
    os.makedirs(os.path.dirname(out_video), exist_ok=True)
    total_dur = float(timeline[-1]["t_end"])
    total_frames = int(round(total_dur * FPS))
    fade_out_start = max(0.5, total_dur - 0.85)
    caption_overlays = _prebuild_caption_overlays(captions, caption_style=caption_style)

    ffmpeg_cmd = [
        "ffmpeg", "-y", "-loglevel", "warning",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "pipe:0",
        "-i", audio_wav,
        "-filter_complex",
        f"[1:a]atrim=0:{total_dur:.4f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d=0.20,afade=t=out:st={fade_out_start:.4f}:d=0.85,"
        f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]",
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "fast", "-crf", "19",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
        "-tag:v", "avc1",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        "-shortest",
        out_video,
    ]
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)

    # Keep middle thumbnail per cut for instant storyboard generation
    thumbs: list[tuple[dict[str, Any], np.ndarray]] = []
    global_frame = 0

    for cut_idx, seg in enumerate(timeline):
        f_start = int(round(seg["t_start"] * FPS))
        f_end = int(round(seg["t_end"] * FPS))
        n_frames = max(1, f_end - f_start)
        style = seg["style"]
        base_crop = max(1.0, float(seg.get("crop_zoom", 1.0)))

        if seg["type"] == "image":
            img = cv2.imread(seg["path"])
            if img is None:
                img = np.zeros((H, W, 3), dtype=np.uint8)
            frames = [img] * n_frames
            focus_y = 0.38
        else:
            frames = _load_video_frames(seg["path"], float(seg["src_start"]), n_frames)
            focus_y = 0.45

        mid_k = n_frames // 2
        for k in range(n_frames):
            p = k / max(1, n_frames - 1)
            if style == "smooth":
                zoom = base_crop * (1.00 + 0.05 * p)
            elif style == "punch":
                punch = 0.065 * math.exp(-k / 2.2)
                zoom = base_crop * (1.01 + punch + 0.025 * p)
            elif style == "drop":
                punch = 0.11 * math.exp(-k / 2.8)
                zoom = base_crop * (1.01 + punch + 0.03 * p)
            elif style == "photo_in":
                punch = 0.04 * math.exp(-k / 2.0)
                zoom = base_crop * (1.02 + 0.09 * p + punch)
            elif style == "photo_out":
                zoom = base_crop * (1.13 - 0.10 * p)
            else:
                zoom = base_crop

            flash_alpha = 0.0
            if style == "drop" and k < 4:
                flash_alpha = 0.42 * ((4 - k) / 4.0) ** 1.6

            fade_mult = 1.0
            if global_frame < 8:
                fade_mult = (global_frame + 1) / 8.0
            elif global_frame >= total_frames - 22:
                rem = max(0, total_frames - 1 - global_frame)
                fade_mult = rem / 22.0

            warped = _fit_cover_zoom(frames[k], zoom=zoom, focus_y=focus_y)
            graded = _color_grade(warped, grade=grade, flash_alpha=flash_alpha, fade_mult=fade_mult)
            if caption_overlays:
                graded = _composite_caption(graded, global_frame / FPS, caption_overlays)
            if k == mid_k:
                thumbs.append((seg, cv2.resize(graded, (162, 288))))

            assert proc.stdin is not None
            proc.stdin.write(graded.tobytes())
            global_frame += 1

        if on_progress:
            pct = min(98.0, ((cut_idx + 1) / len(timeline)) * 100.0)
            on_progress(pct, f"Rendered cut {cut_idx + 1}/{len(timeline)} ({seg['name']})")

    assert proc.stdin is not None
    proc.stdin.close()
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg render exited with code {ret}")

    # Build storyboard contact sheet
    if thumbs:
        tw, th = 162, 288
        cols = min(6, len(thumbs))
        rows = (len(thumbs) + cols - 1) // cols
        canvas = np.zeros((rows * th, cols * tw, 3), dtype=np.uint8)
        for i, (seg, thumb) in enumerate(thumbs):
            timg = thumb.copy()
            cv2.rectangle(timg, (0, 0), (tw, 26), (14, 14, 16), -1)
            tag = "DROP" if seg["style"] == "drop" else f"#{seg['index']:02d}"
            color = (60, 185, 255) if seg["style"] == "drop" else (225, 225, 230)
            cv2.putText(
                timg,
                f"{tag} {seg['t_start']:.1f}s",
                (6, 18),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                color,
                1,
                cv2.LINE_AA,
            )
            r, c = divmod(i, cols)
            canvas[r * th : (r + 1) * th, c * tw : (c + 1) * tw] = timg
        cv2.imwrite(out_storyboard, canvas, [cv2.IMWRITE_JPEG_QUALITY, 86])

    size_mb = round(os.path.getsize(out_video) / (1024 * 1024), 2)
    return {
        "video_path": out_video,
        "storyboard_path": out_storyboard,
        "frames": global_frame,
        "duration": round(total_dur, 2),
        "cuts": len(timeline),
        "size_mb": size_mb,
    }
