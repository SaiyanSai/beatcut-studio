"""URL parsing and person-name media discovery (Instagram Reels + YouTube Shorts/Videos)."""
from __future__ import annotations

import json
import random
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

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


_DISCOVERY_CACHE: dict[tuple[str, int], list[dict[str, str]]] = {}


def _ddg_search_html(query: str, max_retries: int = 3) -> str:
    endpoints = [
        "https://lite.duckduckgo.com/lite/?" + urllib.parse.urlencode({"q": query}),
        "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query}),
    ]
    for endpoint in endpoints:
        for attempt in range(1, max_retries + 1):
            req = urllib.request.Request(endpoint, headers=HEADERS)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    body = resp.read().decode("utf-8", errors="ignore")
                if "instagram.com/" in urllib.parse.unquote(body):
                    return body
                # If endpoint returned an empty/rate-limited page, move to fallback endpoint
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 502, 503, 504):
                    time.sleep(2.0 * attempt + random.uniform(0.3, 1.0))
                    continue
                break
            except Exception:
                if attempt < max_retries:
                    time.sleep(1.5 * attempt)
    return ""


def discover_instagram_reels(person_name: str, limit: int = 12) -> list[dict[str, str]]:
    """Find relevant Instagram reels & posts for a person via DuckDuckGo Lite/HTML search."""
    name = person_name.strip()
    if not name:
        return []

    cache_key = (name.lower(), limit)
    if cache_key in _DISCOVERY_CACHE:
        return list(_DISCOVERY_CACHE[cache_key])

    queries = [
        f'site:instagram.com/reel "{name}"',
        f'site:instagram.com/p "{name}"',
    ]
    found: list[dict[str, str]] = []
    seen: set[str] = set()

    for qi, q in enumerate(queries):
        if len(found) >= limit:
            break
        if qi > 0:
            time.sleep(2.0)
        try:
            html = urllib.parse.unquote(_ddg_search_html(q))
        except Exception:
            continue

        for m in re.finditer(r"instagram\.com/(reel|p)/([A-Za-z0-9_-]{8,16})", html):
            kind, code = m.group(1).lower(), m.group(2)
            norm = f"https://www.instagram.com/{kind}/{code}/"
            if norm in seen:
                continue
            seen.add(norm)
            found.append({
                "url": norm,
                "platform": "instagram",
                "id": code,
                "title": f"{name} · IG {kind.title()} ({code})",
                "source": "discovery",
            })
            if len(found) >= limit:
                break

    if found:
        _DISCOVERY_CACHE[cache_key] = list(found)
    return found


def discover_youtube_videos(person_name: str, limit: int = 8) -> list[dict[str, Any]]:
    """Find relevant YouTube Shorts / vertical clips for a person via yt-dlp flat search."""
    name = person_name.strip()
    if not name:
        return []

    search_expr = f'ytsearch{max(limit * 3, 15)}:"{name}" shorts OR reel'
    name_tokens = [tok for tok in re.split(r"\s+", name.lower()) if len(tok) >= 3]
    cmd = [
        "yt-dlp",
        "--js-runtimes", "node",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        search_expr,
    ]
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            vid = entry.get("id")
            if not vid or vid in seen:
                continue
            dur = entry.get("duration") or 0
            if dur and dur > 210:
                continue
            title = entry.get("title") or ""
            haystack = f"{title} {entry.get('channel') or ''} {entry.get('uploader') or ''}".lower()
            if name_tokens and not any(tok in haystack for tok in name_tokens):
                continue
            seen.add(vid)
            found.append({
                "url": f"https://www.youtube.com/watch?v={vid}",
                "platform": "youtube",
                "id": vid,
                "title": title or f"{name} · YouTube ({vid})",
                "duration": dur,
                "thumbnail": entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "source": "discovery",
            })
            if len(found) >= limit:
                break
    except Exception:
        pass
    return found


def discover_by_person(
    person_name: str,
    platforms: list[str] | None = None,
    max_items: int = 12,
) -> list[dict[str, Any]]:
    """Discover relevant reels & YouTube videos for a person name across selected platforms."""
    plats = [p.lower() for p in (platforms or ["instagram", "youtube"])]
    results: list[dict[str, Any]] = []

    if "instagram" in plats and "youtube" in plats:
        ig_lim = max(4, int(round(max_items * 0.65)))
        yt_lim = max(2, max_items - ig_lim)
        results.extend(discover_instagram_reels(person_name, limit=ig_lim))
        results.extend(discover_youtube_videos(person_name, limit=yt_lim))
    elif "instagram" in plats:
        results.extend(discover_instagram_reels(person_name, limit=max_items))
    elif "youtube" in plats:
        results.extend(discover_youtube_videos(person_name, limit=max_items))

    return results[:max_items]
