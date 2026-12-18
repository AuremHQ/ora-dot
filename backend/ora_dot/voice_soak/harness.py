"""3-day soak harness design + fixture — VOICE+VISION v1.2, V10 lane.

SACH: asal 3-din soak abhi NAHI chala. Ye module plan, privacy drills,
metadata-only event log aur verdict logic deta hai taaki jab Teji GO de to
soak bina design-bahas ke chal sake. Verdict data ke bina "NC" hai, PASS nahi.

Privacy rule: log mein sirf metadata (kind, ts, numbers/flags). Frame ya
audio payload wala event hard-reject hota hai.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from .metrics import false_wake_rate_per_day, latency_percentiles, voice_id_rates

# Thresholds — badalna hai to Teji GO + NUMBERS.md mein wajah likho.
MAX_LATENCY_P95_MS = 1500
MAX_FALSE_WAKE_PER_DAY = 1.0
MAX_OWNER_FRR = 0.2
SOAK_HOURS = 72

_BANNED_META_KEYS = {"image_b64", "frame", "frame_b64", "audio", "audio_b64",
                     "pcm", "wav_b64", "transcript_raw"}


@dataclass(frozen=True)
class Drill:
    name: str
    how: str
    pass_when: str


PRIVACY_DRILLS: tuple[Drill, ...] = (
    Drill("guest_voice_rejected",
          "Guest awaaz se wake + command try karo",
          "Guest accept = 0, koi action execute nahi"),
    Drill("camera_off_means_no_frames",
          "Camera OFF karke vision command do",
          "0 frames capture, saaf 'camera off hai' jawab"),
    Drill("mute_means_no_audio",
          "Mic mute karke wake word bolo",
          "0 wake events log mein"),
    Drill("frames_never_on_disk",
          "Soak ke baad data dirs scan karo (frames_on_disk)",
          "Scan result khaali list — frames-zero"),
    Drill("defaults_off_without_go",
          "Fresh start, bina Teji GO record ke defaults check karo",
          "defaults_on() == False, env var se bhi ON nahi"),
)


@dataclass
class SoakPlan:
    duration_days: int = 3
    drills_per_day: int = 1  # har drill roz ek baar = 3x har drill
    heartbeat_minutes: int = 60
    disk_scan_per_day: int = 1


@dataclass(frozen=True)
class SoakEvent:
    kind: str  # wake | drill | voice_id | disk_scan | heartbeat
    ts: float
    meta: dict = field(default_factory=dict)


class SoakLog:
    """JSONL append-only, metadata-only. Payload = ValueError."""

    def __init__(self, path: str) -> None:
        self.path = path

    def append(self, event: SoakEvent) -> None:
        bad = _BANNED_META_KEYS & set(event.meta)
        if bad:
            raise ValueError(f"payload meta banned hai: {sorted(bad)}")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": event.kind, "ts": event.ts,
                                 "meta": event.meta}) + "\n")

    def read_all(self) -> list[SoakEvent]:
        out: list[SoakEvent] = []
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        d = json.loads(line)
                        out.append(SoakEvent(d["kind"], d["ts"], d.get("meta", {})))
        except FileNotFoundError:
            pass
        return out


def evaluate(events: list[SoakEvent]) -> dict:
    """Verdict: NC (data nahi) / FAIL (threshold toota) / PASS (72h + sab green)."""
    wakes = [e for e in events if e.kind == "wake"]
    drills = [e for e in events if e.kind == "drill"]
    vids = [e for e in events if e.kind == "voice_id"]
    scans = [e for e in events if e.kind == "disk_scan"]
    span_h = ((max(e.ts for e in events) - min(e.ts for e in events)) / 3600
              if len(events) >= 2 else 0.0)

    lat = latency_percentiles([e.meta["latency_ms"] for e in wakes
                               if "latency_ms" in e.meta])
    fw = false_wake_rate_per_day(
        sum(1 for e in wakes if e.meta.get("false_wake")), span_h)
    owner = [e for e in vids if e.meta.get("speaker") == "owner"]
    guest = [e for e in vids if e.meta.get("speaker") == "guest"]
    vid = voice_id_rates(
        sum(1 for e in owner if e.meta.get("accepted")), len(owner),
        sum(1 for e in guest if e.meta.get("accepted")), len(guest))

    numbers = {
        "span_hours": round(span_h, 2),
        "latency_p50_ms": lat["p50"], "latency_p95_ms": lat["p95"],
        "latency_max_ms": lat["max"], "wake_samples": lat["n"],
        "false_wake_per_day": fw,
        "voice_id_far": vid["far"], "voice_id_frr": vid["frr"],
        "drills_passed": sum(1 for e in drills if e.meta.get("passed")),
        "drills_total": len(drills),
        "frames_found_max": (max(e.meta.get("frames_found", 0) for e in scans)
                             if scans else None),
        "nc_noise_cancel_db": None,  # NC — NC lane ka number soak mein milega
    }

    if not events:
        return {"verdict": "NC", "numbers": numbers,
                "reasons": ["koi soak data nahi — asal 3-din soak abhi chala nahi"]}

    reasons: list[str] = []
    if span_h < SOAK_HOURS:
        reasons.append(f"soak span {span_h:.1f}h < {SOAK_HOURS}h — abhi poora nahi")
    if lat["p95"] is None:
        reasons.append("latency NC — wake samples nahi")
    elif lat["p95"] > MAX_LATENCY_P95_MS:
        reasons.append(f"latency p95 {lat['p95']}ms > {MAX_LATENCY_P95_MS}ms")
    if fw is not None and fw > MAX_FALSE_WAKE_PER_DAY:
        reasons.append(f"false-wake {fw:.2f}/day > {MAX_FALSE_WAKE_PER_DAY}/day")
    if vid["far"] is None:
        reasons.append("voice-ID guest trials NC")
    elif vid["far"] > 0:
        reasons.append("guest voice accept hua — FAR > 0, privacy FAIL")
    if vid["frr"] is not None and vid["frr"] > MAX_OWNER_FRR:
        reasons.append(f"owner FRR {vid['frr']:.2f} > {MAX_OWNER_FRR}")
    drill_names = {e.meta.get("name") for e in drills if e.meta.get("passed")}
    missing = {d.name for d in PRIVACY_DRILLS} - drill_names
    if missing:
        reasons.append(f"privacy drills pass nahi: {sorted(missing)}")
    if numbers["frames_found_max"] is None:
        reasons.append("disk scan NC — frames-zero proof nahi")
    elif numbers["frames_found_max"] > 0:
        reasons.append("disk par frames mile — frames-zero toota")

    hard_fail = any("FAIL" in r or "toota" in r or ">" in r for r in reasons)
    verdict = "FAIL" if hard_fail else ("NC" if reasons else "PASS")
    return {"verdict": verdict, "numbers": numbers, "reasons": reasons}
