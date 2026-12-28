"""Free cloud-LLM continuous story caption generator with English & authentic Tanglish support."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LLM_CONFIG_PATH = os.path.join(BASE_DIR, "data", "llm_config.json")

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)

TANGLISH_MARKERS = {
    "paathaale", "paathu", "romba", "semma", "vera", "azhagu", "thalaivi", "kadhal",
    "kuthu", "macha", "machan", "chellam", "uyir", "pattu", "manasu", "ippo", "dhaan",
    "konjam", "kannu", "theriyala", "mudiyala", "aagudhu", "aagidum", "iruku", "irukku",
    "avaloda", "avanoda", "unna", "enna", "vandha", "pona", "sirippu", "vaazhkai", "mass",
    "ennamo", "oru", "nee", "naan", "namma", "thaan", "vaanga", "podu", "marana",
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


def _detect_casing(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "sentence"
    upper = sum(1 for c in letters if c.isupper())
    lower = sum(1 for c in letters if c.islower())
    if upper == len(letters) and len(letters) >= 4:
        return "upper"
    if lower == len(letters) and len(letters) >= 4:
        return "lower"
    return "sentence"


def _detect_language(sample: str, requested_lang: str) -> str:
    req = (requested_lang or "auto").strip().lower()
    if req in ("tanglish", "english"):
        return req
    tokens = set(re.findall(r"[a-zA-Z]+", sample.lower()))
    if tokens & TANGLISH_MARKERS:
        return "tanglish"
    return "english"


def _extract_json_array(raw_text: str) -> list[str] | None:
    """Robustly parse a JSON string array even if wrapped in markdown fences or extra text."""
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    # Try direct JSON parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            if parsed and isinstance(parsed[0], list):
                parsed = parsed[0]
            cleaned = [str(x).strip() for x in parsed if str(x).strip()]
            if len(cleaned) >= 3:
                return cleaned
        if isinstance(parsed, dict):
            for k in ("captions", "lines", "story", "items"):
                if isinstance(parsed.get(k), list):
                    cleaned = [str(x).strip() for x in parsed[k] if str(x).strip()]
                    if len(cleaned) >= 3:
                        return cleaned
    except Exception:
        pass

    # Regex fallback: find first [...] block
    m = re.search(r"\[[\s\S]*\]", text)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, list):
                if parsed and isinstance(parsed[0], list):
                    parsed = parsed[0]
                cleaned = [str(x).strip() for x in parsed if str(x).strip()]
                if len(cleaned) >= 3:
                    return cleaned
        except Exception:
            pass
    return None


def _build_llm_messages(
    sample_caption: str,
    n_lines: int,
    lang: str,
    casing: str,
    person_name: str,
    song_title: str,
    variation: int,
) -> tuple[str, str]:
    tanglish_guide = (
        "LANGUAGE: TANGLISH (natural spoken Chennai/Tamil written in English letters smoothly mixed with everyday English).\n"
        "Use authentic colloquial Tamil Instagram reel phrasing — examples of GOOD natural Tanglish:\n"
        '- "Avaloda smile paathaale full day bright aagidum"\n'
        '- "Oru second kooda kannu edukka mudiyala"\n'
        '- "Ippo dhaan manasu konjam calm aagudhu"\n'
        '- "Indha look vera level mass-a iruku"\n'
        '- "Repeat-la paathute irukalam pola thonudhu"\n'
        "NEVER invent fake/broken Tamil words or awkward literal translations. Keep every line natural and crisp."
        if lang == "tanglish"
        else "LANGUAGE: Natural modern English matching the exact dialect/slang of the sample caption."
    )

    sys_prompt = (
        "You are an expert Instagram Reels creative director writing ONE continuous, cohesive story across sequential on-screen captions.\n"
        "STRICT RULES:\n"
        f"1. Write EXACTLY {n_lines} short sequential caption lines (5 to 11 words each) that form ONE unbroken story.\n"
        "2. Line 1 MUST keep the user's exact sample caption (or translate Line 1 naturally into Tanglish ONLY if Language is TANGLISH and the sample is purely English).\n"
        "3. Lines 2..N MUST directly continue the EXACT plot, characters, emotion, and premise of the user's sample caption — NEVER switch to generic lines about 'beat drops' or 'frames' unless the sample itself is about that.\n"
        f"4. Match the sample caption's exact casing ({casing}), tone, humor/romance/drama, and emoji style (if the sample has no emojis, use zero emojis).\n"
        f"5. {tanglish_guide}\n"
        f"6. Return ONLY a valid JSON array of {n_lines} strings. No markdown fences, no numbering, no explanation."
    )

    angle_hint = ""
    if variation > 0:
        angles = [
            "Take a slightly more emotional/heartfelt twist in the continuation.",
            "Take a more playful, witty twist in the continuation.",
            "Make the buildup more dramatic with a memorable closing punchline.",
        ]
        angle_hint = f"\nCreative variation #{variation}: {angles[(variation - 1) % len(angles)]}"

    user_prompt = (
        f'Sample caption (Line 1): "{sample_caption}"\n'
        f"Total sequential story lines needed: {n_lines}\n"
        f"Context (use subtly only if it fits the story): person='{person_name or 'the star'}', soundtrack='{song_title or 'upbeat track'}'."
        f"{angle_hint}\n"
        f"Output ONLY a JSON array of {n_lines} strings."
    )
    return sys_prompt, user_prompt


def _call_gemini(api_key: str, sys_prompt: str, user_prompt: str) -> tuple[list[str] | None, str]:
    for model in ("gemini-2.5-flash", "gemini-2.0-flash"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = json.dumps({
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.85, "responseMimeType": "application/json"},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            txt = data["candidates"][0]["content"]["parts"][0]["text"]
            lines = _extract_json_array(txt)
            if lines:
                return lines, f"gemini ({model})"
        except Exception:
            continue
    return None, ""


def _call_openai_compat(
    endpoint: str,
    model: str,
    sys_prompt: str,
    user_prompt: str,
    api_key: str = "",
    extra_headers: dict[str, str] | None = None,
    timeout: int = 22,
) -> list[str] | None:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)

    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.85,
    }).encode("utf-8")
    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    txt = data["choices"][0]["message"]["content"]
    return _extract_json_array(txt)


def _generate_via_cloud_llm(
    sample_caption: str,
    n_lines: int,
    lang: str,
    casing: str,
    person_name: str,
    song_title: str,
    variation: int,
) -> tuple[list[str] | None, str, str]:
    """Call configured free cloud LLM (Gemini / Groq / OpenRouter) or Pollinations keyless API."""
    sys_prompt, user_prompt = _build_llm_messages(
        sample_caption, n_lines, lang, casing, person_name, song_title, variation
    )
    cfg = load_llm_config()
    prov = cfg.get("provider", "")
    key = cfg.get("api_key", "")

    # 1. Configured Free Cloud Provider (Gemini / Groq / OpenRouter / OpenAI)
    if key:
        if prov == "gemini":
            lines, label = _call_gemini(key, sys_prompt, user_prompt)
            if lines:
                return lines, label, ""
        elif prov == "groq":
            for model in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
                try:
                    lines = _call_openai_compat("https://api.groq.com/openai/v1/chat/completions", model, sys_prompt, user_prompt, api_key=key)
                    if lines:
                        return lines, f"groq ({model})", ""
                except Exception:
                    continue
        elif prov == "openrouter":
            for model in ("google/gemma-3-27b-it:free", "meta-llama/llama-3.3-70b-instruct:free", "qwen/qwen3-8b:free"):
                try:
                    lines = _call_openai_compat(
                        "https://openrouter.ai/api/v1/chat/completions",
                        model,
                        sys_prompt,
                        user_prompt,
                        api_key=key,
                        extra_headers={"HTTP-Referer": "https://beatcut.studio", "X-Title": "BeatCut Studio"},
                    )
                    if lines:
                        return lines, f"openrouter ({model})", ""
                except Exception:
                    continue
        elif prov == "openai":
            try:
                lines = _call_openai_compat("https://api.openai.com/v1/chat/completions", "gpt-4o-mini", sys_prompt, user_prompt, api_key=key)
                if lines:
                    return lines, "openai (gpt-4o-mini)", ""
            except Exception:
                pass

    # 2. Keyless Free Cloud Fallback: Pollinations OpenAI-compatible API
    last_err = ""
    for attempt in range(2):
        try:
            lines = _call_openai_compat(
                "https://text.pollinations.ai/openai",
                "openai-fast",
                sys_prompt,
                user_prompt,
                timeout=22,
            )
            if lines:
                return lines, "pollinations (free cloud)", ""
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            if exc.code in (429, 502, 503):
                time.sleep(2.5)
                continue
            break
        except Exception as exc:
            last_err = str(exc)
            break

    notice = (
        f"Free keyless LLM unavailable ({last_err or 'rate-limited'}). "
        "Add a free Gemini (aistudio.google.com) or Groq (console.groq.com) API key in Story Captions for unlimited Tanglish & English AI stories."
    )
    return None, "template-fallback", notice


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
            (0.25, pre_d1 - 0.12, "Hook"),
            (pre_d1, d1 - 0.08, "Build"),
            (d1, mid_groove - 0.15, "Drop 1"),
            (mid_groove, breakdown - 0.15, "Groove"),
            (breakdown, d2 - 0.10, "Pause"),
            (d2, outro - 0.15, "Drop 2"),
            (outro, max(outro + 1.8, dur - 0.45), "Finale"),
        ]

    n_segs = max(8, min(16, int(round(dur / 5.5))))
    seg_len = (dur - 0.8) / n_segs
    windows = []
    for idx in range(n_segs):
        ts = round(0.3 + idx * seg_len, 2)
        te = round(min(dur - 0.35, ts + seg_len - 0.18), 2)
        if idx == 0:
            label = "Hook"
        elif idx == n_segs - 1:
            label = "Finale"
        elif any(abs(d - ts) <= seg_len * 0.55 for d in drops):
            label = f"Drop {idx}"
        else:
            label = f"Part {idx + 1}"
        windows.append((ts, te, label))
    return windows


def _fallback_lines(sample: str, n_lines: int, lang: str, casing: str) -> list[str]:
    if lang == "tanglish":
        cont = [
            "Oru second kooda kannu edukka mudiyala",
            "Ippo dhaan real vibe start aagudhu",
            "Every single look vera level-a iruku",
            "Konjam pause... indha moment-a feel pannu",
            "Manasu full-a idhe dhaan odite iruku",
            "Repeat-la paathute irukalam pola thonudhu",
            "Indha vibe marakka mudiyadha oru memory",
            "Semma mood, zero skips all the way",
        ]
    else:
        cont = [
            "Wait for what happens right after that",
            "And suddenly the whole moment shifts completely",
            "Every second just keeps getting better than the last",
            "Hold that thought for just one heartbeat",
            "Because this is the part nobody forgets",
            "Still replaying this exact moment on loop",
            "Honestly couldn't have written a better ending",
            "Some moments just stay with you all day",
        ]

    def fmt(s: str) -> str:
        if casing == "lower":
            return s.lower()
        if casing == "upper":
            return s.upper()
        return s

    out = [sample]
    idx = 0
    while len(out) < n_lines:
        out.append(fmt(cont[idx % len(cont)]))
        idx += 1
    return out[:n_lines]


def generate_story_captions(
    sample_caption: str,
    beats_info: dict[str, Any] | None = None,
    person_name: str = "",
    song_title: str = "",
    language_mode: str = "auto",
    variation: int = 0,
) -> dict[str, Any]:
    """Generate a prompt-faithful continuous caption story using a free cloud LLM (English or Tanglish)."""
    sample = sample_caption.strip()
    if not sample:
        return {"style": None, "provider": "", "notice": "", "captions": []}

    casing = _detect_casing(sample)
    lang = _detect_language(sample, language_mode)
    windows = _compute_windows(beats_info)
    n_lines = len(windows)

    llm_lines, provider, notice = _generate_via_cloud_llm(
        sample_caption=sample,
        n_lines=n_lines,
        lang=lang,
        casing=casing,
        person_name=person_name,
        song_title=song_title,
        variation=variation,
    )

    if llm_lines:
        lines = list(llm_lines)
        while len(lines) < n_lines:
            lines.append(lines[-1])
        lines = lines[:n_lines]
    else:
        lines = _fallback_lines(sample, n_lines, lang, casing)

    dur = float((beats_info or {}).get("duration") or 30.0)
    captions = []
    for idx, ((ts, te, beat_label), text) in enumerate(zip(windows, lines), start=1):
        captions.append({
            "index": idx,
            "beat_label": beat_label,
            "t_start": round(max(0.0, ts), 2),
            "t_end": round(min(dur, max(ts + 0.8, te)), 2),
            "text": text,
        })

    return {
        "style": {"language": lang, "casing": casing},
        "provider": provider,
        "notice": notice,
        "captions": captions,
    }
