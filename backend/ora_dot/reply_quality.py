"""Reply-quality self-healing check (Teji 2026-12-16).

Sach jo is module ki wajah hai: gap detection (F0) sirf
ability-missing / mana pakadta tha. Model jab ek hi sentence
baar-baar dohrane lage (degeneration loop — Teji ki asli chat me
ek line 40+ baar aayi), to koi check use pakadta hi nahi tha,
isliye self-healing chup raha.

Ye check final-reply boundary par chalta hai (gap gate se pehle):
ek hi sentence/line 3+ baar repeat ho to loop kaat kar sentence
ek baar rakhta hai, aur info deta hai taaki caller audit me
'reply_quality' event likhe — aage se Dot khud pakdega.
"""
from __future__ import annotations

import re
from collections import Counter

_MIN_REPEATS = 3
_SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]+|\S[^\n]*")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _units(reply: str) -> list[str]:
    units = []
    for line in reply.split("\n"):
        for match in _SENTENCE_RE.findall(line):
            unit = match.strip()
            if len(unit) >= 12:  # chhoti lines ("Theek hai.") loop nahi
                units.append(unit)
    return units


def detect_repetition(reply: str):
    """Loop mila to {unit, count} warna None."""
    if not reply or len(reply) < 60:
        return None
    counts = Counter(_norm(u) for u in _units(reply))
    if not counts:
        return None
    unit, count = counts.most_common(1)[0]
    if count >= _MIN_REPEATS:
        return {"unit": unit, "count": count}
    return None


_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")
_DEV_MAP = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l", "क्ष": "ksh",
    "ज्ञ": "gy", "ा": "a", "ि": "i", "ी": "ee", "ु": "u",
    "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o",
    "ौ": "au", "ं": "n", "ः": "h", "ँ": "n", "्": "",
    "़": "", "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}


def clean_script_mix(reply: str):
    """Hinglish Roman reply me ghusa Devanagari sign/word saaf karo.

    S2 sample: "dikhawat" ke peeche Devanagari aa-sign chipak gaya
    tha. Asli Hindi (Devanagari-majority) reply untouched rehti hai;
    sirf Latin-majority reply ka isolated script-mix Roman hota hai.
    Returns (clean, {"fixed": n})."""
    text = reply or ""
    dev = _DEVANAGARI.findall(text)
    if not dev:
        return text, {"fixed": 0}
    latin = len(_LATIN.findall(text))
    if latin == 0 or len(dev) > max(12, latin * 0.3):
        return text, {"fixed": 0}
    fixed = 0
    out = []
    for ch in text:
        if ch in _DEV_MAP:
            out.append(_DEV_MAP[ch])
            fixed += 1
        elif _DEVANAGARI.match(ch):
            fixed += 1  # unknown sign drop, garble se behtar
        else:
            out.append(ch)
    return "".join(out), {"fixed": fixed}


# Raw directory dump guard (Teji 2026-12-17 18:21): model ne
# list_dir ka poora output (2567 items) reply me copy kar diya tha.
# Pattern: "path (N items):" ke baad filename tokens ki lambi kataar,
# ya bina header ke 60+ filename-like tokens ek saath.
_DUMP_HEADER_RE = re.compile(
    r"(?P<head>[^\n]{0,120}?\(\s*(?P<count>\d+)\s+items?\s*\)\s*:)"
    r"(?P<body>.*)", re.DOTALL)
_FILENAME_TOKEN_RE = re.compile(r"\S+\.[A-Za-z0-9]{1,8}\b|\S+/")


def trim_raw_dump(reply: str):
    """(clean, trimmed_count). Dump segment -> summary line only."""
    text = reply or ""
    m = _DUMP_HEADER_RE.search(text)
    if m and len(_FILENAME_TOKEN_RE.findall(m.group("body"))) >= 30:
        count = int(m.group("count"))
        summary = (f"{m.group('head')} {count} items hain — poori list "
                   f"chat me nahi dikha raha, jo file chahiye naam bolo.")
        return text[:m.start()] + summary, count
    tokens = _FILENAME_TOKEN_RE.findall(text)
    if len(tokens) >= 60 and len(text) > 2000:
        # Bina header wala dump: pehla prose paragraph rakho.
        head = text.split("\n\n")[0].strip()
        if head and len(head) < 500:
            return (head + f"\n\n({len(tokens)} file-naam wali lambi "
                    f"list kaat di — jo chahiye naam bolo.)"), len(tokens)
    return text, 0


def apply_reply_quality(reply: str):
    """(clean_reply, info_or_None). Normal reply untouched."""
    reply, dump_count = trim_raw_dump(reply or "")
    reply, script_info = clean_script_mix(reply)
    if dump_count:
        info = detect_repetition(reply)
        base = {"unit": "", "count": 0, "dump_trimmed": dump_count,
                "script_fixed": script_info["fixed"]}
        return reply, {**base, **(info or {})}
    info = detect_repetition(reply)
    if info is None:
        if script_info["fixed"]:
            return reply, {"unit": "", "count": 0,
                           "script_fixed": script_info["fixed"]}
        return reply, None
    info = {**info, "script_fixed": script_info["fixed"]}
    seen = False
    kept: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+|\n", reply):
        part = part.strip()
        if not part:
            continue
        if info["unit"] in _norm(part):
            if seen:
                continue  # loop ki baaki copies kaat do
            seen = True
        kept.append(part)
    clean = " ".join(kept).strip()
    if not clean:
        clean = reply.split(".")[0].strip() + "."
    return clean, info
