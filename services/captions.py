"""Continuous tone-matched story caption generator for beat-synced vertical reels."""
from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)


def _extract_emojis(text: str) -> list[str]:
    found = EMOJI_RE.findall(text)
    out: list[str] = []
    for chunk in found:
        for ch in chunk:
            if ch != "\ufe0f" and ch not in out:
                out.append(ch)
    return out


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
    words = [w for w in re.findall(r"[A-Za-z]+", text) if len(w) > 2]
    if words and sum(1 for w in words if w[0].isupper()) / len(words) >= 0.72:
        return "title"
    return "sentence"


def _apply_casing(text: str, casing: str) -> str:
    if casing == "upper":
        return text.upper()
    if casing == "lower":
        return text.lower()
    if casing == "title":
        return " ".join(w[0].upper() + w[1:] if w else w for w in text.split(" "))
    # sentence case: preserve intentional caps like POV, Tamil, etc.
    if text and text[0].islower():
        return text[0].upper() + text[1:]
    return text


def analyze_caption_style(sample: str) -> dict[str, Any]:
    """Detect tone, casing, emoji vocabulary, POV framing, and cadence from a user's sample caption."""
    clean = sample.strip()
    low = clean.lower()
    emojis = _extract_emojis(clean)
    casing = _detect_casing(clean)
    has_ellipsis = "..." in clean or "…" in clean
    has_bang = "!" in clean
    is_pov = low.startswith("pov") or "pov:" in low or low.startswith("when ") or low.startswith("me when")

    # Classify tone bucket by keywords + emoji signals
    scores = {
        "tanglish": 0,
        "hype": 0,
        "romantic": 0,
        "savage": 0,
        "playful": 0,
        "cinematic": 0,
    }
    tanglish_words = ["mass", "semma", "vera level", "azhagu", "thalaivi", "kadhal", "kuthu", "macha", "vibe", "rasathi", "chellam", "uyir", "tamil", "pattu", "marana"]
    hype_words = ["beat", "drop", "fire", "lit", "banger", "energy", "crazy", "insane", "dance", "vibe", "hit", "boom", "go off", "wait for", "wait till", "watch"]
    romantic_words = ["love", "heart", "smile", "crush", "dream", "pretty", "gorgeous", "angel", "eyes", "fall", "magical", "soft", "sweet", "forever", "soul", "glow"]
    savage_words = ["queen", "main character", "own", "unbothered", "aura", "slay", "crown", "level", "iconic", "untouchable", "boss", "serve", "ate", "no competition"]
    playful_words = ["not me", "literally", "stop", "help", "can't", "obsessed", "rewatch", "loop", "sorry", "excuse me", "who allowed", "illegal"]
    cinematic_words = ["frame", "golden", "hour", "sunset", "cinema", "movie", "scene", "light", "story", "moment", "grace", "timeless", "pure", "art"]

    for w in tanglish_words:
        if w in low:
            scores["tanglish"] += 3
    for w in hype_words:
        if w in low:
            scores["hype"] += 2
    for w in romantic_words:
        if w in low:
            scores["romantic"] += 2
    for w in savage_words:
        if w in low:
            scores["savage"] += 2
    for w in playful_words:
        if w in low:
            scores["playful"] += 2
    for w in cinematic_words:
        if w in low:
            scores["cinematic"] += 2

    if any(e in emojis for e in ("🔥", "⚡", "💥", "🥁", "🚀")):
        scores["hype"] += 2
    if any(e in emojis for e in ("❤", "♥", "💖", "💕", "🥹", "😍", "🤍", "🌸")):
        scores["romantic"] += 2
    if any(e in emojis for e in ("👑", "💅", "😎", "🖤", "✨")):
        scores["savage"] += 1
    if any(e in emojis for e in ("😭", "😂", "💀", "🫠", "👀")):
        scores["playful"] += 2

    top_tone = max(scores.items(), key=lambda kv: kv[1])
    tone = top_tone[0] if top_tone[1] > 0 else ("playful" if is_pov else "cinematic")

    return {
        "tone": tone,
        "casing": casing,
        "emojis": emojis,
        "has_ellipsis": has_ellipsis,
        "has_bang": has_bang,
        "is_pov": is_pov,
        "word_count": len(clean.split()),
    }


# Multi-variation continuous 7-beat narrative arcs per tone:
# Slots: [0=Opening Hook (replaced by user's sample), 1=Pre-Drop Build, 2=Drop #1 Payoff,
#         3=Mid-Groove Escalation, 4=Breakdown/Twist, 5=Drop #2 Climax, 6=Outro Mic-Drop]
STORY_ARCS: dict[str, list[list[str]]] = {
    "hype": [
        [
            "Hold on, the rhythm is just warming up",
            "Right on the drop — every frame turns electric",
            "Zero misses, just pure nonstop momentum",
            "Wait... catch your breath for half a second",
            "And then the chorus hits ten times harder",
            "Replay button didn't stand a chance",
        ],
        [
            "Three, two, one — watch the energy flip",
            "Boom. Locked straight into the beat",
            "Every single cut hits right on cue",
            "Give it a beat to breathe...",
            "Full volume now — this is the peak",
            "Tell me you're not watching that again",
        ],
    ],
    "romantic": [
        [
            "Then the sunlight catches that smile for a second",
            "And suddenly the whole soundtrack feels made for this",
            "Every turn looks like a frame out of a favorite film",
            "Just one quiet breath before the rush returns",
            "Heart skipping right on the chorus drop",
            "Some moments just stay on repeat in your head",
        ],
        [
            "Every little glance slows time down a notch",
            "Right as the beat blooms — pure magic on screen",
            "Soft grace meeting unstoppable rhythm",
            "Hold that thought for just one heartbeat...",
            "And it all comes rushing back in full color",
            "Honestly, couldn't look away even if I tried",
        ],
    ],
    "savage": [
        [
            "Give it two seconds before the whole room notices",
            "Main character energy locked right on the drop",
            "Effortless look after effortless look — zero skips",
            "A quick pause just to let it sink in",
            "Now turn the aura all the way up",
            "Standard set. Nobody's topping this cut",
        ],
        [
            "Watch the switch flip right on cue",
            "Walked in and immediately owned every angle",
            "Not a single wasted frame in the sequence",
            "Wait... did you think that was the best part?",
            "Because the real show starts right here",
            "Iconic from the first beat to the fade-out",
        ],
    ],
    "playful": [
        [
            "Wait no, keep watching — it gets even better",
            "Okay yeah, that beat drop just ended me",
            "How is every single clip somehow a 10 out of 10",
            "Hold up, quick breather before I lose it again",
            "Nah this part right here lives rent free now",
            "Me hitting replay for the fourteenth time straight",
        ],
        [
            "Like seriously, brace yourself for the next second",
            "Boom — instantly obsessed, no notes at all",
            "Every transition just keeps raising the bar",
            "Pause for one second... are we seeing this?",
            "And the chorus comes back swinging even harder",
            "Officially stuck on this loop all day",
        ],
    ],
    "tanglish": [
        [
            "Konjam wait pannu — beat drop varudhu",
            "Semma entry right on the kuthu hit",
            "Every single frame vera level elegance",
            "Oru second pause... feel the build-up",
            "Full mass chorus mode unlocked now",
            "Loop-la pottu paaka vendiya vibe idhu",
        ],
        [
            "Hold on — ippo dhaan real magic start aagudhu",
            "Straight fire synced right to the rhythm",
            "Grace plus pure Tamil energy in every cut",
            "Oru chinna breath before the blast...",
            "Vera maari climax right on the beat",
            "Replay button guaranteed — semma cut",
        ],
    ],
    "cinematic": [
        [
            "A quiet second of golden light before everything shifts",
            "Then the rhythm breaks open in full motion",
            "Frame by frame, every color tells the next chapter",
            "A brief hush between the pulses",
            "Before the finale sweeps in at full brilliance",
            "Full circle — ending right where the light began",
        ],
        [
            "The calm before the soundtrack takes over",
            "Every cut landing in step with the pulse",
            "Movement, warmth, and effortless presence",
            "One suspended moment in the middle of the rush",
            "Then the crescendo carries the whole story home",
            "Fade out on the frame you remember most",
        ],
    ],
}


def _try_llm_story(
    sample_caption: str,
    style: dict[str, Any],
    n_lines: int,
    person_name: str,
    song_title: str,
) -> list[str] | None:
    """Optionally use GEMINI_API_KEY if present in env for custom LLM story generation."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    prompt = (
        f"You are writing a continuous {n_lines}-line story of short on-screen Instagram Reel captions "
        f"that match the EXACT tone, casing ({style['casing']}), slang, punctuation, and emoji style of this sample caption:\n"
        f"Sample caption (use this as Line 1 verbatim or lightly tightened): \"{sample_caption}\"\n"
        f"Context: person='{person_name or 'featured star'}', song='{song_title or 'upbeat track'}', tone='{style['tone']}'.\n"
        f"Each line should be 4-11 words, flow continuously like one connected story synced to intro -> build -> beat drop 1 -> groove -> pause -> beat drop 2 -> outro.\n"
        f"Return ONLY a JSON array of {n_lines} strings."
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.8, "responseMimeType": "application/json"},
    }).encode("utf-8")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
    try:
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        arr = json.loads(text)
        if isinstance(arr, list) and len(arr) >= 4 and all(isinstance(x, str) for x in arr):
            return [x.strip() for x in arr[:n_lines] if x.strip()]
    except Exception:
        return None
    return None


def generate_story_captions(
    sample_caption: str,
    beats_info: dict[str, Any] | None = None,
    person_name: str = "",
    song_title: str = "",
    variation: int = 0,
) -> dict[str, Any]:
    """Generate a beat-timed continuous caption story matching the sample caption's exact tone."""
    sample = sample_caption.strip()
    if not sample:
        return {"style": None, "captions": []}

    style = analyze_caption_style(sample)
    dur = float((beats_info or {}).get("duration") or 30.0)
    drops = sorted(float(d) for d in (beats_info or {}).get("drops", []) if 2.0 < float(d) < dur - 2.0)

    if dur <= 38.0:
        d1 = drops[0] if len(drops) >= 1 else round(dur * 0.16, 2)
        d2 = drops[-1] if len(drops) >= 2 and (drops[-1] - d1) >= 6.0 else round(dur * 0.58, 2)
        pre_d1 = max(1.6, round(d1 - 1.5, 2))
        mid_groove = round(d1 + (d2 - d1) * 0.44, 2)
        breakdown = max(mid_groove + 2.2, round(d2 - 2.0, 2))
        outro = max(d2 + 3.5, round(dur - 4.2, 2))

        windows = [
            (0.25, pre_d1 - 0.12, "Hook"),
            (pre_d1, d1 - 0.08, "Build"),
            (d1, mid_groove - 0.15, "Drop 1"),
            (mid_groove, breakdown - 0.15, "Groove"),
            (breakdown, d2 - 0.10, "Pause"),
            (d2, outro - 0.15, "Drop 2"),
            (outro, max(outro + 1.8, dur - 0.45), "Finale"),
        ]
    else:
        # Multi-minute reel: pace one continuous caption beat every ~5.5s, anchored near drops
        n_segs = max(8, min(20, int(round(dur / 5.5))))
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

    llm_lines = _try_llm_story(sample, style, len(windows), person_name, song_title)
    if llm_lines and len(llm_lines) == len(windows):
        lines = llm_lines
    else:
        arcs = STORY_ARCS.get(style["tone"], STORY_ARCS["cinematic"])
        # Chain variations for multi-minute stories so lines stay varied and continuous
        combined_arc: list[str] = []
        for v in range(len(arcs)):
            combined_arc.extend(arcs[(variation + v) % len(arcs)])
        raw_lines = [sample]
        while len(raw_lines) < len(windows):
            raw_lines.extend(combined_arc)
        raw_lines = raw_lines[: len(windows)]

        lines = [sample]
        emojis = style["emojis"]
        for i, line in enumerate(raw_lines[1:], start=1):
            txt = line
            if i == 2 and song_title and len(song_title) <= 18 and "soundtrack" in txt.lower():
                txt = txt.replace("soundtrack", song_title).replace("Soundtrack", song_title)
            elif i == 5 and person_name and len(person_name) <= 20 and style["tone"] in ("savage", "romantic") and variation % 2 == 1:
                txt = f"{person_name} — {txt[0].lower()}{txt[1:]}"

            txt = _apply_casing(txt, style["casing"])
            if style["has_bang"] and not txt.endswith(("!", "?", "...")):
                if i % 3 == 2:
                    txt = txt + "!"
            if emojis and (i % 3 == 2 or i == len(windows) - 1):
                em = emojis[(i + variation) % len(emojis)]
                if em not in txt:
                    txt = f"{txt} {em}"
            lines.append(txt)

    captions = []
    for idx, ((ts, te, beat_label), text) in enumerate(zip(windows, lines), start=1):
        captions.append({
            "index": idx,
            "beat_label": beat_label,
            "t_start": round(max(0.0, ts), 2),
            "t_end": round(min(dur, max(ts + 0.8, te)), 2),
            "text": text,
        })

    return {"style": style, "captions": captions}
