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


def apply_reply_quality(reply: str):
    """(clean_reply, info_or_None). Normal reply untouched."""
    info = detect_repetition(reply)
    if info is None:
        return reply, None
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
