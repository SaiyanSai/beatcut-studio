"""URL parsing and fast, fresh, rotating person-name media discovery (Instagram Reels + YouTube)."""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISTORY_PATH = os.path.join(BASE_DIR, "data", "discovery_history.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

IG_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/(reel|p)/([A-Za-z0-9_-]{6,20})/?",
    re.IGNORECASE,
)
YT_RE = re.compile(
    r"https?://(?:(?:www\.|m\.)?youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)

IG_QUERY_TEMPLATES = [
    'site:instagram.com/reel "{name}"',
    'site:instagram.com/reel "{name}" saree',
    'site:instagram.com/reel "{name}" dance',
    'site:instagram.com/reel "{name}" edit',
    'site:instagram.com/reel "{name}" photoshoot',
    'site:instagram.com/reel "{name}" song',
    'site:instagram.com/reel "{name}" look',
    'site:instagram.com/reel "{name}" glam',
    'site:instagram.com/reel "{name}" tamil',
    'site:instagram.com/reel "{name}" trending',
    'site:instagram.com/reel "{name}" viral',
    'site:instagram.com/reel "{name}" outfit',
    'site:instagram.com/reel "{name}" 2025',
    'site:instagram.com/reel "{name}" 2026',
    'site:instagram.com/p "{name}"',
    'site:instagram.com/p "{name}" photoshoot',
]

YT_QUERY_TEMPLATES = [
    '"{name}" shorts',
    '"{name}" reel edit',
    '"{name}" saree look shorts',
    '"{name}" dance video shorts',
    '"{name}" aesthetic status',
    '"{name}" photoshoot shorts',
    '"{name}" new video',
    '"{name}" glam shorts',
]

DDGS_BACKENDS = ("google", "yahoo", "bing", "yandex")


def _load_history() -> dict[str, Any]:
    if not os.path.exists(HISTORY_PATH):
        return {}
    try:
        with open(HISTORY_PATH, "r") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_history(hist: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(HISTORY_PATH), exist_ok=True)
    with open(HISTORY_PATH, "w") as f:
        json.dump(hist, f, indent=2)


def get_seen_count(person_name: str) -> int:
    key = person_name.strip().lower()
    hist = _load_history()
    return len(hist.get(key, {}).get("seen_ids", []))


def reset_discovery_history(person_name: str = "") -> dict[str, Any]:
    hist = _load_history()
    key = person_name.strip().lower()
    if key:
        hist.pop(key, None)
    else:
        hist = {}
    _save_history(hist)
    return {"reset": key or "all"}


def parse_urls_from_text(raw_text: str) -> list[dict[str, str]]:
    """Extract normalized Instagram and YouTube URLs from freeform text or numbered lists."""
    items: list[dict[str, str]] = []
    seen: set[str] = set()

    for line in raw_text.splitlines():
        for m in IG_RE.finditer(line):
            kind, code = m.group(1).lower(), m.group(2)
            norm = f"https://www.instagram.com/{kind}/{code}/"
            if norm not in seen:
                seen.add(norm)
                items.append({
                    "url": norm,
                    "platform": "instagram",
                    "id": code,
                    "title": f"Instagram {kind.title()} ({code})",
                })
        for m in YT_RE.finditer(line):
            vid = m.group(1)
            norm = f"https://www.youtube.com/watch?v={vid}"
            if norm not in seen:
                seen.add(norm)
                items.append({
                    "url": norm,
                    "platform": "youtube",
                    "id": vid,
                    "title": f"YouTube Video ({vid})",
                })
    return items


def _search_ig_urls_ddgs(query: str, max_results: int = 20, deadline: float | None = None) -> list[tuple[str, str, str]]:
    """Fast multi-backend search via ddgs returning (kind, code, title) tuples."""
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    found: list[tuple[str, str, str]] = []
    for backend in DDGS_BACKENDS:
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            rows = list(DDGS(timeout=4).text(query, max_results=max_results, backend=backend))
        except Exception:
            continue
        for row in rows:
            href = urllib.parse.unquote(str(row.get("href") or ""))
            m = re.search(r"instagram\.com/(reel|p)/([A-Za-z0-9_-]{8,16})", href, re.I)
            if m:
                found.append((m.group(1).lower(), m.group(2), str(row.get("title") or "").strip()))
        if found:
            return found
    return found


def _search_ig_urls_ddg_lite(query: str) -> list[tuple[str, str, str]]:
    """Lightweight fallback directly to DuckDuckGo Lite HTML."""
    endpoint = "https://lite.duckduckgo.com/lite/?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(endpoint, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            if resp.status != 200:
                return []
            body = urllib.parse.unquote(resp.read().decode("utf-8", errors="ignore"))
        return [
            (m.group(1).lower(), m.group(2), "")
            for m in re.finditer(r"instagram\.com/(reel|p)/([A-Za-z0-9_-]{8,16})", body)
        ]
    except Exception:
        return []


def discover_instagram_reels(
    person_name: str,
    limit: int = 12,
    exclude_ids: set[str] | None = None,
    cursor_start: int = 0,
    time_budget_sec: float = 5.5,
) -> tuple[list[dict[str, str]], int]:
    """Rotate across diverse Instagram search queries and return fresh unseen reels/posts quickly."""
    name = person_name.strip()
    if not name:
        return [], cursor_start

    excluded = set(exclude_ids or set())
    found: list[dict[str, str]] = []
    seen_now: set[str] = set()
    n_templates = len(IG_QUERY_TEMPLATES)
    max_queries = min(3, n_templates)
    cursor = cursor_start
    deadline = time.monotonic() + time_budget_sec

    for step in range(max_queries):
        if len(found) >= limit or time.monotonic() >= deadline:
            break
        q = IG_QUERY_TEMPLATES[cursor % n_templates].format(name=name)
        cursor = (cursor + 1) % n_templates

        hits = _search_ig_urls_ddgs(q, max_results=20, deadline=deadline)
        if not hits and time.monotonic() < deadline - 1.5:
            hits = _search_ig_urls_ddg_lite(q)

        batch: list[dict[str, str]] = []
        for kind, code, raw_title in hits:
            if code in excluded or code in seen_now:
                continue
            seen_now.add(code)
            clean_title = raw_title[:68].strip() if raw_title else f"{name} · IG {kind.title()} ({code})"
            batch.append({
                "url": f"https://www.instagram.com/{kind}/{code}/",
                "platform": "instagram",
                "id": code,
                "title": clean_title,
                "source": "discovery",
            })
        random.shuffle(batch)
        for item in batch:
            found.append(item)
            if len(found) >= limit:
                break

    return found, cursor


def discover_youtube_videos(
    person_name: str,
    limit: int = 8,
    exclude_ids: set[str] | None = None,
    cursor_start: int = 0,
    time_budget_sec: float = 12.0,
) -> tuple[list[dict[str, Any]], int]:
    """Rotate across YouTube search queries and return fresh unseen relevant Shorts/Videos."""
    name = person_name.strip()
    if not name:
        return [], cursor_start

    excluded = set(exclude_ids or set())
    name_tokens = [tok for tok in re.split(r"\s+", name.lower()) if len(tok) >= 3]
    n_templates = len(YT_QUERY_TEMPLATES)
    found: list[dict[str, Any]] = []
    seen_now: set[str] = set()
    cursor = cursor_start
    deadline = time.monotonic() + time_budget_sec

    for _ in range(min(2, n_templates)):
        if len(found) >= limit or time.monotonic() >= deadline:
            break
        q_str = YT_QUERY_TEMPLATES[cursor % n_templates].format(name=name)
        cursor = (cursor + 1) % n_templates
        search_expr = f"ytsearch{max(limit * 3, 18)}:{q_str}"
        cmd = [
            "yt-dlp",
            "--js-runtimes", "node",
            "--flat-playlist",
            "--dump-json",
            "--no-warnings",
            search_expr,
        ]
        try:
            rem = max(4.0, deadline - time.monotonic())
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=rem)
            batch: list[dict[str, Any]] = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                vid = entry.get("id")
                if not vid or vid in excluded or vid in seen_now:
                    continue
                dur = entry.get("duration") or 0
                if dur and dur > 210:
                    continue
                title = entry.get("title") or ""
                haystack = f"{title} {entry.get('channel') or ''} {entry.get('uploader') or ''}".lower()
                if name_tokens and not any(tok in haystack for tok in name_tokens):
                    continue
                seen_now.add(vid)
                batch.append({
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "platform": "youtube",
                    "id": vid,
                    "title": title or f"{name} · YouTube ({vid})",
                    "duration": dur,
                    "thumbnail": entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "source": "discovery",
                })
            random.shuffle(batch)
            for item in batch:
                found.append(item)
                if len(found) >= limit:
                    break
        except Exception:
            continue

    return found, cursor


def discover_by_person(
    person_name: str,
    platforms: list[str] | None = None,
    max_items: int = 12,
    exclude_ids: list[str] | None = None,
    fresh: bool = True,
) -> dict[str, Any]:
    """
    Discover brand-new unseen reels & YouTube videos for a person name each time,
    persisting seen IDs and rotating search queries so every edit gets fresh footage.
    """
    key = person_name.strip().lower()
    plats = [p.lower() for p in (platforms or ["instagram"])]
    hist = _load_history()
    rec = hist.get(key, {"seen_ids": [], "ig_cursor": 0, "yt_cursor": 0})

    excluded = set(exclude_ids or [])
    if fresh:
        excluded.update(rec.get("seen_ids", []))

    results: list[dict[str, Any]] = []
    ig_cursor = int(rec.get("ig_cursor", 0))
    yt_cursor = int(rec.get("yt_cursor", 0))

    if "instagram" in plats and "youtube" in plats:
        ig_lim = max(4, int(round(max_items * 0.65)))
        yt_lim = max(2, max_items - ig_lim)
        ig_items, ig_cursor = discover_instagram_reels(
            person_name, limit=ig_lim, exclude_ids=excluded, cursor_start=ig_cursor, time_budget_sec=3.8
        )
        yt_items, yt_cursor = discover_youtube_videos(
            person_name, limit=yt_lim, exclude_ids=excluded, cursor_start=yt_cursor, time_budget_sec=3.8
        )
        results.extend(ig_items)
        results.extend(yt_items)
    elif "instagram" in plats:
        ig_items, ig_cursor = discover_instagram_reels(
            person_name, limit=max_items, exclude_ids=excluded, cursor_start=ig_cursor, time_budget_sec=5.5
        )
        results.extend(ig_items)
    elif "youtube" in plats:
        yt_items, yt_cursor = discover_youtube_videos(
            person_name, limit=max_items, exclude_ids=excluded, cursor_start=yt_cursor, time_budget_sec=6.0
        )
        results.extend(yt_items)

    # If everything was already seen (exhausted pool), wrap around cleanly with a short budget
    wrapped = False
    if not results and fresh and rec.get("seen_ids"):
        wrapped = True
        rec["seen_ids"] = []
        if "instagram" in plats:
            ig_items, ig_cursor = discover_instagram_reels(
                person_name, limit=max_items, exclude_ids=set(), cursor_start=ig_cursor, time_budget_sec=2.5
            )
            results.extend(ig_items)
        if "youtube" in plats and len(results) < max_items:
            yt_items, yt_cursor = discover_youtube_videos(
                person_name, limit=max_items - len(results), exclude_ids=set(), cursor_start=yt_cursor, time_budget_sec=2.5
            )
            results.extend(yt_items)

    results = results[:max_items]
    new_seen = list(rec.get("seen_ids", []))
    for r in results:
        if r["id"] not in new_seen:
            new_seen.append(r["id"])
    rec["seen_ids"] = new_seen[-200:]
    rec["ig_cursor"] = ig_cursor
    rec["yt_cursor"] = yt_cursor
    hist[key] = rec
    _save_history(hist)

    return {
        "items": results,
        "seen_total": len(rec["seen_ids"]),
        "wrapped": wrapped,
    }
