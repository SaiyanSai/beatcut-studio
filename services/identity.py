"""Automatic same-person face verification using OpenCV YuNet + SFace ONNX models."""
from __future__ import annotations

import os
import urllib.request
from typing import Any, Callable

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.path.join(BASE_DIR, "models")

YUNET_PATH = os.path.join(MODELS_DIR, "face_detection_yunet_2023mar.onnx")
SFACE_PATH = os.path.join(MODELS_DIR, "face_recognition_sface_2021dec.onnx")

YUNET_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
SFACE_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx"

LogCallback = Callable[[str, str], None]

_RECOGNIZER_CACHE: Any = None


def ensure_face_models(on_log: LogCallback | None = None) -> tuple[str, str]:
    os.makedirs(MODELS_DIR, exist_ok=True)
    for path, url, label in [
        (YUNET_PATH, YUNET_URL, "YuNet face detector"),
        (SFACE_PATH, SFACE_URL, "SFace identity recognizer"),
    ]:
        if not os.path.exists(path) or os.path.getsize(path) < 50_000:
            if on_log:
                on_log("info", f"Downloading {label} model...")
            urllib.request.urlretrieve(url, path)
    return YUNET_PATH, SFACE_PATH


def _get_recognizer() -> Any:
    global _RECOGNIZER_CACHE
    ensure_face_models()
    if _RECOGNIZER_CACHE is None:
        _RECOGNIZER_CACHE = cv2.FaceRecognizerSF.create(SFACE_PATH, "")
    return _RECOGNIZER_CACHE


def _extract_faces_from_frame(frame_bgr: np.ndarray, max_dim: int = 640) -> list[dict[str, Any]]:
    """Detect faces with YuNet and return L2-normalized SFace embeddings for clear faces."""
    h, w = frame_bgr.shape[:2]
    scale = min(1.0, max_dim / max(h, w))
    img = cv2.resize(frame_bgr, (int(w * scale), int(h * scale))) if scale < 1.0 else frame_bgr
    ih, iw = img.shape[:2]

    detector = cv2.FaceDetectorYN.create(YUNET_PATH, "", (iw, ih), 0.72, 0.3, 10)
    _, faces = detector.detect(img)
    if faces is None or len(faces) == 0:
        return []

    recognizer = _get_recognizer()
    out: list[dict[str, Any]] = []
    # Sort by face area * score descending (focus on primary subject, max 3 faces per frame)
    ranked = sorted(faces, key=lambda f: float(f[2] * f[3] * f[-1]), reverse=True)[:3]
    for face in ranked:
        fw, fh = float(face[2]), float(face[3])
        if fw < 24 or fh < 24:
            continue
        try:
            aligned = recognizer.alignCrop(img, face)
            feat = recognizer.feature(aligned).reshape(-1).astype(np.float32)
            norm = float(np.linalg.norm(feat))
            if norm > 1e-6:
                feat = feat / norm
                out.append({
                    "emb": feat,
                    "score": float(face[-1]),
                    "area_frac": float((fw * fh) / max(1, iw * ih)),
                })
        except Exception:
            continue
    return out


def extract_clip_faces(clip: dict[str, Any]) -> list[dict[str, Any]]:
    """Sample frames from a video or image clip and extract timestamped face embeddings."""
    ensure_face_models()
    path = clip["path"]
    samples: list[dict[str, Any]] = []

    if clip["type"] == "image":
        img = cv2.imread(path)
        if img is None:
            return []
        for f in _extract_faces_from_frame(img):
            samples.append({"t": 0.0, **f})
        return samples

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        return []
    fps = cap.get(cv2.CAP_PROP_FPS) or float(clip.get("fps") or 30.0)
    dur = float(clip.get("duration") or 5.0)

    # Combine candidate best_starts with evenly distributed timestamps across the clip
    cand_times = list(clip.get("best_starts") or [])
    for frac in (0.15, 0.32, 0.50, 0.68, 0.84):
        t = round(dur * frac, 2)
        if all(abs(t - ct) >= 0.7 for ct in cand_times):
            cand_times.append(t)
    cand_times = sorted(t for t in cand_times if 0.0 <= t < max(0.2, dur - 0.1))[:8]

    for t in cand_times:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(t * fps)))
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        for f in _extract_faces_from_frame(frame):
            samples.append({"t": t, **f})
    cap.release()
    return samples


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


def filter_same_person_clips(
    analyzed_clips: list[dict[str, Any]],
    similarity_threshold: float = 0.34,
    on_log: LogCallback | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Find the dominant person across all source posts and filter out clips showing a different person.
    Also prioritizes video start timestamps where that exact person's face is clearly visible.
    """
    if len(analyzed_clips) <= 1:
        return analyzed_clips, {"enabled": True, "kept": len(analyzed_clips), "rejected": 0, "no_face": 0}

    ensure_face_models(on_log=on_log)

    # 1. Extract face embeddings per clip and group representative embeddings by source_id
    clip_faces: dict[str, list[dict[str, Any]]] = {}
    source_embs: dict[str, list[np.ndarray]] = {}

    for clip in analyzed_clips:
        faces = extract_clip_faces(clip)
        clip_faces[clip["path"]] = faces
        if faces:
            sid = clip["source_id"]
            # Keep up to 3 strongest embeddings per clip for consensus clustering
            top_f = sorted(faces, key=lambda x: x["score"] * (0.5 + x["area_frac"]), reverse=True)[:3]
            source_embs.setdefault(sid, []).extend([x["emb"] for x in top_f])

    if not source_embs:
        if on_log:
            on_log("warn", "No clear faces detected in clips — skipping identity filter.")
        return analyzed_clips, {"enabled": True, "kept": len(analyzed_clips), "rejected": 0, "no_face": len(analyzed_clips)}

    # 2. Build consensus cluster across distinct source posts (so 1 photo carousel can't dominate 10 videos)
    source_ids = list(source_embs.keys())
    # Representative unit centroid per source post (or medoid-like best embedding)
    candidate_anchors: list[tuple[str, np.ndarray]] = []
    for sid in source_ids:
        for emb in source_embs[sid][:2]:
            candidate_anchors.append((sid, emb))

    best_cluster_sids: set[str] = set()
    best_cluster_embs: list[np.ndarray] = []
    best_score = -1.0

    for _, anchor in candidate_anchors:
        matched_sids: set[str] = set()
        matched_embs: list[np.ndarray] = []
        sim_sum = 0.0
        for sid in source_ids:
            sims = [_cosine(anchor, e) for e in source_embs[sid]]
            max_s = max(sims)
            if max_s >= similarity_threshold:
                matched_sids.add(sid)
                best_idx = int(np.argmax(sims))
                matched_embs.append(source_embs[sid][best_idx])
                sim_sum += max_s
        # Score prioritizes number of distinct matching source posts, then average tightness
        cluster_score = len(matched_sids) * 10.0 + sim_sum
        if cluster_score > best_score:
            best_score = cluster_score
            best_cluster_sids = matched_sids
            best_cluster_embs = matched_embs

    if not best_cluster_embs:
        return analyzed_clips, {"enabled": True, "kept": len(analyzed_clips), "rejected": 0, "no_face": 0}

    centroid = np.mean(np.stack(best_cluster_embs, axis=0), axis=0)
    centroid = centroid / max(1e-6, float(np.linalg.norm(centroid)))

    # 3. Verify every clip against the dominant person centroid & refine video start points
    kept: list[dict[str, Any]] = []
    rejected_items: list[dict[str, Any]] = []
    no_face_clips: list[dict[str, Any]] = []

    for clip in analyzed_clips:
        faces = clip_faces.get(clip["path"], [])
        if not faces:
            clip["face_similarity"] = None
            clip["face_status"] = "no_face"
            no_face_clips.append(clip)
            continue

        scored_faces = [( _cosine(centroid, f["emb"]), f["t"], f["score"] ) for f in faces]
        scored_faces.sort(reverse=True)
        best_sim = scored_faces[0][0]
        clip["face_similarity"] = round(best_sim, 3)

        if best_sim >= similarity_threshold:
            clip["face_status"] = "matched"
            # Re-order video best_starts so timestamps with the matched person's face come first!
            if clip["type"] == "video":
                matched_ts: list[float] = []
                for sim, t, _ in scored_faces:
                    if sim >= similarity_threshold and all(abs(t - mt) >= 1.6 for mt in matched_ts):
                        matched_ts.append(round(float(t), 2))
                    if len(matched_ts) >= 3:
                        break
                if matched_ts:
                    # Keep original high-motion starts as fallback tail
                    for orig_t in clip.get("best_starts", []):
                        if all(abs(orig_t - mt) >= 1.6 for mt in matched_ts):
                            matched_ts.append(orig_t)
                    clip["best_starts"] = matched_ts[:4]
            kept.append(clip)
        else:
            clip["face_status"] = "different_person"
            rejected_items.append({
                "name": clip["name"],
                "source_id": clip["source_id"],
                "similarity": round(best_sim, 3),
            })
            if on_log:
                on_log(
                    "warn",
                    f"Identity filter removed {clip['name']} (different person · similarity {best_sim:.2f} < {similarity_threshold:.2f})",
                )

    # Safety fallback: if strict filtering left fewer than 2 clips, keep no-face clips as backup
    if len(kept) < 2 and no_face_clips:
        needed = 2 - len(kept)
        kept.extend(no_face_clips[:needed])
        no_face_clips = no_face_clips[needed:]

    if not kept:
        kept = analyzed_clips

    summary = {
        "enabled": True,
        "threshold": similarity_threshold,
        "dominant_sources": len(best_cluster_sids),
        "total_sources_with_faces": len(source_ids),
        "kept": len(kept),
        "rejected": len(rejected_items),
        "no_face_skipped": len(no_face_clips),
        "rejected_items": rejected_items,
    }
    if on_log:
        on_log(
            "ok",
            f"Same-person face lock: kept {len(kept)} verified clips across {len({c['source_id'] for c in kept})} posts "
            f"(filtered {len(rejected_items)} different-person, {len(no_face_clips)} faceless).",
        )
    return kept, summary
