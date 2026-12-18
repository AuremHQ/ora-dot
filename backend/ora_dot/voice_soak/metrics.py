"""Soak numbers — latency, false-wake, voice-ID, frames-zero disk scan.

NC rule: data nahi hai to number None (NC = not collected). Kabhi 0 ya
andaaza number nahi likha jata — NUMBERS.md mein NC dikhega jab tak asal
soak na chale.
"""
from __future__ import annotations

import os

FRAME_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".raw", ".yuv"}


def latency_percentiles(samples_ms: list[float]) -> dict:
    if not samples_ms:
        return {"p50": None, "p95": None, "max": None, "n": 0}
    s = sorted(samples_ms)

    def pct(q: float) -> float:
        idx = min(len(s) - 1, max(0, round(q * (len(s) - 1))))
        return s[idx]

    return {"p50": pct(0.50), "p95": pct(0.95), "max": s[-1], "n": len(s)}


def false_wake_rate_per_day(false_wakes: int, hours: float) -> float | None:
    if hours <= 0:
        return None
    return false_wakes / (hours / 24.0)


def voice_id_rates(owner_accepts: int, owner_total: int,
                   guest_accepts: int, guest_total: int) -> dict:
    """FAR = guest accept rate (0 hona chahiye), FRR = owner reject rate."""
    far = round(guest_accepts / guest_total, 4) if guest_total else None
    frr = round(1 - owner_accepts / owner_total, 4) if owner_total else None
    return {"far": far, "frr": frr,
            "owner_total": owner_total, "guest_total": guest_total}


def frames_on_disk(roots: list[str]) -> list[str]:
    """Frames-zero proof: diye gaye roots mein koi frame/image file nahi honi chahiye."""
    found: list[str] = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if os.path.splitext(name)[1].lower() in FRAME_EXTS:
                    found.append(os.path.join(dirpath, name))
    return sorted(found)
