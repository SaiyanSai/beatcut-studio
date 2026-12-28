"""Lightweight, user-first free cloud-LLM story caption generator (English & Tanglish)."""
from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LLM_CONFIG_PATH = os.path.join(BASE_DIR, "data", "llm_config.json")

TANGLISH_MARKERS = {
    "paathaale", "paathu", "romba", "semma", "vera", "azhagu", "thalaivi", "kadhal",
    "kuthu", "macha", "machan", "chellam", "uyir", "pattu", "manasu", "ippo", "dhaan",
    "konjam", "kannu", "theriyala", "mudiyala", "aagudhu", "aagidum", "iruku", "irukku",
    "avaloda", "avanoda", "unna", "enna", "vandha", "pona", "sirippu", "vaazhkai", "mass",
    "ennamo", "oru", "nee", "naan", "namma", "thaan", "vaanga", "podu", "innaiku", "aana",
    "nenachen", "poganum", "illa", "la", "da", "di", "bro", "amma", "appa", "seri",
}


def detect_provider_from_key(api_key: str) -> str:
    k = api_key.strip()
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("gsk_"):
        return "groq"
    if k.startswith("sk-or-"):
        return "openrouter"
    if k.startswith("sk-"):
        return "openai"
    return "gemini"


def load_llm_config() -> dict[str, str]:
    """Load free cloud LLM credentials from data/llm_config.json or environment variables."""
    cfg: dict[str, str] = {"provider": "", "api_key": ""}
    if os.path.exists(LLM_CONFIG_PATH):
        try:
            with open(LLM_CONFIG_PATH, "r") as f:
                saved = json.load(f)
            if saved.get("api_key"):
                cfg["api_key"] = saved["api_key"].strip()
                cfg["provider"] = saved.get("provider") or detect_provider_from_key(cfg["api_key"])
                return cfg
        except Exception:
            pass

    for env_name, prov in [
        ("GEMINI_API_KEY", "gemini"),
        ("GROQ_API_KEY", "groq"),
        ("OPENROUTER_API_KEY", "openrouter"),
        ("OPENAI_API_KEY", "openai"),
    ]:
        val = os.environ.get(env_name, "").strip()
        if val:
            return {"provider": prov, "api_key": val}
    return cfg


def save_llm_config(api_key: str, provider: str = "") -> dict[str, Any]:
    key = api_key.strip()
    if not key:
        if os.path.exists(LLM_CONFIG_PATH):
            os.remove(LLM_CONFIG_PATH)
        return {"configured": False, "provider": "pollinations-free"}
    prov = provider.strip().lower() or detect_provider_from_key(key)
    os.makedirs(os.path.dirname(LLM_CONFIG_PATH), exist_ok=True)
    with open(LLM_CONFIG_PATH, "w") as f:
        json.dump({"provider": prov, "api_key": key}, f, indent=2)
    return {"configured": True, "provider": prov}


def get_llm_status() -> dict[str, Any]:
    cfg = load_llm_config()
    if cfg.get("api_key"):
        return {"configured": True, "provider": cfg["provider"]}
    return {"configured": False, "provider": "pollinations-free"}


def _detect_language(sample: str, requested_lang: str) -> str:
    req = (requested_lang or "auto").strip().lower()
    if req in ("tanglish", "english"):
        return req
    tokens = set(re.findall(r"[a-zA-Z]+", sample.lower()))
    if len(tokens & TANGLISH_MARKERS) >= 2:
        return "tanglish"
    return "auto"


def _extract_lines(raw_text: str, expected_n: int) -> list[str] | None:
    """Parse a JSON string array (stripping <think> tags/fences) or fallback to clean lines."""
    text = re.sub(r"<think>[\s\S]*?</think>", "", raw_text or "", flags=re.IGNORECASE).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text).strip()

    def _clean_list(items: list[Any]) -> list[str]:
        out = []
        for x in items:
            s = str(x).strip()
            if s:
                out.append(s)
        return out

    # 1. Direct JSON parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            if parsed and isinstance(parsed[0], list):
                parsed = parsed[0]
            cleaned = _clean_list(parsed)
            if len(cleaned) >= 2:
                return cleaned
        if isinstance(parsed, dict):
            for k in ("captions", "lines", "story", "items"):
                if isinstance(parsed.get(k), list):
                    cleaned = _clean_list(parsed[k])
                    if len(cleaned) >= 2:
                        return cleaned
    except Exception:
        pass

    # 2. First JSON [...] block anywhere in output
    m = re.search(r"\[[\s\S]*\]", text)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, list):
                if parsed and isinstance(parsed[0], list):
                    parsed = parsed[0]
                cleaned = _clean_list(parsed)
                if len(cleaned) >= 2:
                    return cleaned
        except Exception:
            pass

    # 3. Plain newline-separated lines (strip optional numbering/bullets/quotes)
    plain = []
    for raw_line in text.splitlines():
        line = re.sub(r"^\s*(?:\d+[.)]\s*|[-*•]\s*)", "", raw_line).strip()
        line = line.strip('"').strip("'").rstrip(",").strip()
        if line and line not in ("[", "]", "{", "}"):
            plain.append(line)
    if len(plain) >= min(3, expected_n):
        return plain
    return None


def _build_llm_messages(
    sample_caption: str,
    n_lines: int,
    lang: str,
    variation: int,
) -> tuple[str, str]:
    """Build a minimal, unbiased prompt where the user's caption is the sole creative driver."""
    if lang == "tanglish":
        lang_rule = "Write in natural conversational Tanglish (spoken Tamil written in English letters mixed with English)."
    elif lang == "english":
        lang_rule = "Write in natural English."
    else:
        lang_rule = "Match the exact language and dialect of the user's caption."

    sys_prompt = (
        f"Continue the user's caption into a {n_lines}-line sequential story for a short video.\n"
        f"Line 1 must be the user's exact caption verbatim. "
        f"Lines 2 to {n_lines} must naturally continue ONLY the user's own idea, mood, tone, slang, emoji usage, and sentence length—never introduce unrelated themes.\n"
        f"{lang_rule}\n"
        f"Return ONLY a JSON array of {n_lines} strings."
    )

    user_prompt = sample_caption
    if variation > 0:
        user_prompt = f"{sample_caption}\n\n(Give a fresh, different continuation than before.)"
    return sys_prompt, user_prompt


def _http_err_detail(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", errors="ignore")[:180].strip()
    except Exception:
        body = ""
    return f"HTTP {exc.code}" + (f" ({body})" if body and exc.code not in (402, 429) else "")


def _call_gemini(api_key: str, sys_prompt: str, user_prompt: str, n_lines: int) -> tuple[list[str] | None, str, str]:
    last_err = ""
    for model in ("gemini-2.5-flash", "gemini-2.0-flash"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = json.dumps({
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.95, "responseMimeType": "application/json"},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            txt = data["candidates"][0]["content"]["parts"][0]["text"]
            lines = _extract_lines(txt, n_lines)
            if lines:
                return lines, f"gemini ({model})", ""
            last_err = f"{model} returned unparseable output"
        except urllib.error.HTTPError as exc:
            last_err = f"{model}: {_http_err_detail(exc)}"
        except Exception as exc:
            last_err = f"{model}: {exc}"
    return None, "", last_err


def _call_openai_compat(
    endpoint: str,
    model: str,
    sys_prompt: str,
    user_prompt: str,
    n_lines: int,
    api_key: str = "",
    extra_headers: dict[str, str] | None = None,
    timeout: int = 8,
    include_seed: bool = False,
) -> list[str] | None:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)

    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.95,
    }
    if include_seed:
        body["seed"] = random.randint(1, 999999)

    req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    txt = data["choices"][0]["message"].get("content") or ""
    return _extract_lines(txt, n_lines)


def _generate_via_cloud_llm(
    sample_caption: str,
    n_lines: int,
    lang: str,
    variation: int,
) -> tuple[list[str] | None, str, str]:
    """Call configured free cloud LLM (Gemini / Groq / OpenRouter) or keyless free endpoints."""
    sys_prompt, user_prompt = _build_llm_messages(sample_caption, n_lines, lang, variation)
    cfg = load_llm_config()
    prov = cfg.get("provider", "")
    key = cfg.get("api_key", "")
    configured_err = ""

    # 1. Configured Free Cloud Provider (Gemini / Groq / OpenRouter / OpenAI)
    deadline = time.monotonic() + 7.5
    if key:
        if prov == "gemini":
            lines, label, err = _call_gemini(key, sys_prompt, user_prompt, n_lines)
            if lines:
                return lines, label, ""
            configured_err = err
        elif prov == "groq":
            for model in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
                rem = deadline - time.monotonic()
                if rem < 2.0:
                    break
                try:
                    lines = _call_openai_compat(
                        "https://api.groq.com/openai/v1/chat/completions",
                        model, sys_prompt, user_prompt, n_lines, api_key=key, timeout=max(3, int(rem)),
                    )
                    if lines:
                        return lines, f"groq ({model})", ""
                except urllib.error.HTTPError as exc:
                    configured_err = f"groq/{model}: {_http_err_detail(exc)}"
                except Exception as exc:
                    configured_err = f"groq/{model}: {exc}"
        elif prov == "openrouter":
            for model in ("google/gemma-3-27b-it:free", "meta-llama/llama-3.3-70b-instruct:free"):
                rem = deadline - time.monotonic()
                if rem < 2.0:
                    break
                try:
                    lines = _call_openai_compat(
                        "https://openrouter.ai/api/v1/chat/completions",
                        model, sys_prompt, user_prompt, n_lines, api_key=key,
                        extra_headers={"HTTP-Referer": "https://beatcut.studio", "X-Title": "BeatCut Studio"},
                        timeout=max(3, int(rem)),
                    )
                    if lines:
                        return lines, f"openrouter ({model})", ""
                except urllib.error.HTTPError as exc:
                    configured_err = f"openrouter/{model}: {_http_err_detail(exc)}"
                except Exception as exc:
                    configured_err = f"openrouter/{model}: {exc}"
        elif prov == "openai":
            try:
                lines = _call_openai_compat(
                    "https://api.openai.com/v1/chat/completions",
                    "gpt-4o-mini", sys_prompt, user_prompt, n_lines, api_key=key, timeout=7,
                )
                if lines:
                    return lines, "openai (gpt-4o-mini)", ""
            except urllib.error.HTTPError as exc:
                configured_err = f"openai: {_http_err_detail(exc)}"
            except Exception as exc:
                configured_err = f"openai: {exc}"

        return None, "error", f"Configured {prov} API key failed ({configured_err}). Check your key or quota in Section 03."

    # 2. Keyless Free Cloud Endpoint (Pollinations fast — strict 7s timeout for reverse proxies)
    err_txt = ""
    try:
        lines = _call_openai_compat(
            "https://text.pollinations.ai/openai",
            "openai-fast",
            sys_prompt,
            user_prompt,
            n_lines,
            timeout=7,
            include_seed=True,
        )
        if lines:
            return lines, "pollinations (free cloud)", ""
        err_txt = "empty response"
    except urllib.error.HTTPError as exc:
        err_txt = f"HTTP {exc.code}"
    except Exception as exc:
        err_txt = str(exc)

    notice = (
        f"Free keyless LLM unavailable ({err_txt}). "
        "Paste a free Gemini key (aistudio.google.com/apikey) or Groq key (console.groq.com/keys) above for instant unlimited captions."
    )
    return None, "unavailable", notice


def _compute_windows(beats_info: dict[str, Any] | None) -> list[tuple[float, float, str]]:
    dur = float((beats_info or {}).get("duration") or 30.0)
    drops = sorted(float(d) for d in (beats_info or {}).get("drops", []) if 2.0 < float(d) < dur - 2.0)

    if dur <= 38.0:
        d1 = drops[0] if len(drops) >= 1 else round(dur * 0.16, 2)
        d2 = drops[-1] if len(drops) >= 2 and (drops[-1] - d1) >= 6.0 else round(dur * 0.58, 2)
        pre_d1 = max(1.6, round(d1 - 1.5, 2))
        mid_groove = round(d1 + (d2 - d1) * 0.44, 2)
        breakdown = max(mid_groove + 2.2, round(d2 - 2.0, 2))
        outro = max(d2 + 3.5, round(dur - 4.2, 2))
        return [
            (0.25, pre_d1 - 0.12, "Part 1"),
            (pre_d1, d1 - 0.08, "Part 2"),
            (d1, mid_groove - 0.15, "Part 3"),
            (mid_groove, breakdown - 0.15, "Part 4"),
            (breakdown, d2 - 0.10, "Part 5"),
            (d2, outro - 0.15, "Part 6"),
            (outro, max(outro + 1.8, dur - 0.45), "Part 7"),
        ]

    n_segs = max(8, min(16, int(round(dur / 5.5))))
    seg_len = (dur - 0.8) / n_segs
    windows = []
    for idx in range(n_segs):
        ts = round(0.3 + idx * seg_len, 2)
        te = round(min(dur - 0.35, ts + seg_len - 0.18), 2)
        windows.append((ts, te, f"Part {idx + 1}"))
    return windows


def generate_story_captions(
    sample_caption: str,
    beats_info: dict[str, Any] | None = None,
    person_name: str = "",
    song_title: str = "",
    language_mode: str = "auto",
    variation: int = 0,
    allow_single_fallback: bool = False,
) -> dict[str, Any]:
    """Generate a user-faithful continuous caption story via a free cloud LLM (no fake templates)."""
    sample = sample_caption.strip()
    if not sample:
        return {"ok": False, "style": None, "provider": "", "notice": "Enter a sample caption first.", "captions": []}

    lang = _detect_language(sample, language_mode)
    windows = _compute_windows(beats_info)
    n_lines = len(windows)

    llm_lines, provider, notice = _generate_via_cloud_llm(
        sample_caption=sample,
        n_lines=n_lines,
        lang=lang,
        variation=variation,
    )

    if not llm_lines:
        if allow_single_fallback:
            # During automated reel rendering, never inject unrelated canned lines — keep only the user's caption
            ts, te, lbl = windows[0]
            return {
                "ok": False,
                "style": {"language": lang},
                "provider": provider,
                "notice": notice,
                "captions": [{"start": ts, "end": round(max(te, min(float((beats_info or {}).get("duration") or 30.0) - 0.5, 6.0)), 2), "text": sample, "beat_label": lbl}],
            }
        return {
            "ok": False,
            "style": {"language": lang},
            "provider": provider,
            "notice": notice,
            "captions": [],
        }

    # Preserve user's exact caption on Line 1 unless they explicitly requested Tanglish conversion from pure English
    lines = list(llm_lines[:n_lines])
    if language_mode.strip().lower() != "tanglish" or lang == "tanglish":
        lines[0] = sample

    captions = []
    for (ts, te, lbl), text in zip(windows, lines):
        captions.append({
            "start": ts,
            "end": te,
            "text": text,
            "beat_label": lbl,
        })

    return {
        "ok": True,
        "style": {"language": lang},
        "provider": provider,
        "notice": notice,
        "captions": captions,
    }
