"""V4 lane — affect + style router (Teji GO 2026-12-18 15:56 EST,
VOICE+VISION pack v1.2).

Chain: mic PCM / prosody signals (pitch, energy, rate, pause)
    -> heuristic affect (neutral/happy/stressed/serious/tired)
    + camera face signal (interface only — MediaPipe download bina
      Teji GO ke NAHI, DOWNLOADS_NEEDED sirf list hai)
    -> dono agree karein tabhi SUBTLE style shift
    -> style_addendum() voice system prompt me judta hai
       (live_voice.voice_system_addendum ke baad append).

Hard rules:
* Ek signal akela kabhi style nahi badalta. Disagree / missing /
  low-confidence = neutral style, koi shift nahi.
* Serious topic (paisa/karz, health, maut, court/police, accident)
  par override: humor OFF, filler OFF — affect agreement jo bhi ho.
* Dot kabhi user ki emotion ka naam nahi lega ("tum dukhi ho",
  "you sound stressed" — contains_forbidden_affect_claim guard hai,
  addendum me manahi saaf likhi hai). Mirror subtle hai: warmth
  delta max ±0.15, pace 0.92–1.05, stressed par tez mirror nahi,
  dheere aur shaant.
* Accuracy honest: ye heuristic hai, real voices par measured NAHI.
  Spot-check fixture synthetic hai (tests/voice_fixtures/
  affect_spotcheck.json) — uski accuracy sirf fixture ki hai,
  insaanon ki nahi. ACCURACY_LABEL har report me saath jayega.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from typing import Protocol

AFFECTS = ("neutral", "happy", "stressed", "serious", "tired")

ACCURACY_LABEL = (
    "heuristic-unvalidated: synthetic spot-check fixture only, "
    "not measured on real voices — do not quote as real accuracy")

# Download sirf LIST hai. Teji GO ke bina kuch download/install nahi.
DOWNLOADS_NEEDED = [
    {"name": "MediaPipe Face Landmarker (face_landmarker.task)",
     "size_mb": 4, "why": "camera face signal (blendshapes) ke liye",
     "source": "Google MediaPipe model zoo (official)"},
    {"name": "mediapipe Python package (pip)",
     "size_mb": 90, "why": "Face Landmarker runtime, PC par",
     "source": "PyPI mediapipe"},
]

MIN_FACE_CONFIDENCE = 0.55
MIN_VOICE_CONFIDENCE = 0.45


@dataclass(frozen=True)
class ProsodyBaseline:
    """User ki apni aam awaaz — heuristic isi se compare karta hai,
    kisi universal 'khush awaaz' se nahi."""
    pitch_hz: float = 140.0
    energy_rms: float = 0.08
    rate_wpm: float = 150.0


@dataclass(frozen=True)
class ProsodySignals:
    pitch_hz: float          # median F0
    pitch_range_st: float    # pitch ka phailav, semitones
    energy_rms: float        # 0..1
    rate_wpm: float          # words per minute
    pause_ratio: float       # 0..1, khamoshi ka hissa


@dataclass(frozen=True)
class AffectReading:
    affect: str
    confidence: float        # 0..1
    scores: dict = field(default_factory=dict)


def classify_prosody(sig: ProsodySignals,
                     baseline: ProsodyBaseline | None = None
                     ) -> AffectReading:
    """Prosody -> affect heuristic. Signal missing/flat = neutral, 0
    confidence (andaaza kabhi sach nahi banta)."""
    base = baseline or ProsodyBaseline()
    if (sig.pitch_hz <= 0 or sig.energy_rms <= 0 or sig.rate_wpm <= 0
            or base.pitch_hz <= 0 or base.energy_rms <= 0
            or base.rate_wpm <= 0):
        return AffectReading("neutral", 0.0, {})

    pitch_dev = math.log2(sig.pitch_hz / base.pitch_hz)      # octaves
    energy_dev = math.log2(sig.energy_rms / base.energy_rms)
    rate_dev = (sig.rate_wpm - base.rate_wpm) / base.rate_wpm
    pause = min(max(sig.pause_ratio, 0.0), 1.0)
    wide = max(0.0, (sig.pitch_range_st - 4.0) / 4.0)       # khula sur
    narrow = max(0.0, (4.0 - sig.pitch_range_st) / 4.0)     # bandha sur

    scores = {
        # Baseline ke paas sab = neutral mazboot.
        "neutral": 1.2 - 2.0 * (abs(pitch_dev) + abs(energy_dev)
                                + abs(rate_dev)) - abs(pause - 0.18),
        # Uncha sur + khula range + energy + thodi tez = happy.
        "happy": (2.2 * pitch_dev + 1.4 * wide + 0.8 * energy_dev
                  + 1.2 * rate_dev - 1.5 * pause),
        # Uncha par bandha sur + bahut tez + loud + pause na ke barabar.
        "stressed": (2.0 * pitch_dev + 1.6 * narrow + 1.0 * energy_dev
                     + 2.4 * rate_dev - 2.0 * pause),
        # Neecha bandha sur + dheere + lambe pause, energy normal.
        "serious": (-2.4 * pitch_dev + 1.6 * narrow - 1.8 * rate_dev
                    + 2.2 * max(0.0, pause - 0.18)
                    - 0.4 * abs(energy_dev)),
        # Energy bahut kam + dheere + bahut pause = tired. Threshold
        # ke bina halki-si kam energy wala neutral bhi tired ban jata.
        "tired": (2.6 * max(0.0, -energy_dev - 0.3)
                  + 2.0 * max(0.0, -rate_dev - 0.1)
                  + 3.2 * max(0.0, pause - 0.22)
                  - 0.8 * pitch_dev - 0.25),
    }
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top, second = ranked[0], ranked[1]
    margin = top[1] - second[1]
    confidence = min(0.95, max(0.0, margin / 1.5))
    if top[0] != "neutral" and confidence < 0.15:
        return AffectReading("neutral", confidence, scores)
    return AffectReading(top[0], confidence, scores)


def extract_prosody(pcm16: bytes, sample_rate: int,
                    transcript: str = "") -> ProsodySignals:
    """PCM16 mono se pitch/energy/pause, transcript se rate.
    Pitch: frame-wise autocorrelation median (koi model/download nahi).
    Khamoshi = neutral-safe zero signals."""
    n = len(pcm16) // 2
    if n == 0 or sample_rate <= 0:
        return ProsodySignals(0, 0, 0, 0, 0)
    samples = [v / 32768.0 for v in struct.unpack(f"<{n}h", pcm16[:2 * n])]
    energy = math.sqrt(sum(v * v for v in samples) / n)

    frame = max(1, int(sample_rate * 0.02))          # 20 ms frames
    silent = 0
    total_frames = 0
    pitches = []
    for start in range(0, n - frame + 1, frame):
        chunk = samples[start:start + frame]
        rms = math.sqrt(sum(v * v for v in chunk) / frame)
        total_frames += 1
        if rms < 0.01:
            silent += 1
            continue
        f0 = _autocorr_f0(chunk, sample_rate)
        if f0:
            pitches.append(f0)
    pause_ratio = silent / total_frames if total_frames else 0.0

    if not pitches or energy < 0.005:
        return ProsodySignals(0, 0, 0, 0, pause_ratio)
    pitches.sort()
    median = pitches[len(pitches) // 2]
    lo = pitches[max(0, int(len(pitches) * 0.1))]
    hi = pitches[min(len(pitches) - 1, int(len(pitches) * 0.9))]
    pitch_range = 12 * math.log2(hi / lo) if lo > 0 and hi > lo else 0.0

    seconds = n / sample_rate
    words = len((transcript or "").split())
    rate = words / seconds * 60 if seconds > 0 and words else 0.0
    return ProsodySignals(median, pitch_range, energy, rate, pause_ratio)


def _autocorr_f0(chunk, sample_rate, lo_hz=60, hi_hz=400):
    """Ek frame ka F0 autocorrelation se; na mile to None."""
    mean = sum(chunk) / len(chunk)
    x = [v - mean for v in chunk]
    min_lag = max(1, int(sample_rate / hi_hz))
    max_lag = min(len(x) - 1, int(sample_rate / lo_hz))
    best_lag, best = None, 0.0
    energy = sum(v * v for v in x)
    if energy <= 0:
        return None
    for lag in range(min_lag, max_lag + 1):
        corr = sum(x[i] * x[i + lag] for i in range(len(x) - lag))
        if corr > best:
            best, best_lag = corr, lag
    if best_lag is None or best / energy < 0.3:
        return None
    return sample_rate / best_lag


# --- camera face signal: interface only ----------------------------------

@dataclass(frozen=True)
class FaceAffectSignal:
    affect: str              # AFFECTS me se ek
    confidence: float        # 0..1
    source: str = "camera"


class FaceAffectProvider(Protocol):
    """Camera provider ka contract. Asli provider MediaPipe Face
    Landmarker se blendshapes padhega — download Teji GO ke baad hi
    (DOWNLOADS_NEEDED). Tab tak UnavailableFaceProvider sach bolta hai."""
    def sample(self) -> FaceAffectSignal | None: ...


class UnavailableFaceProvider:
    unavailable_reason = (
        "MediaPipe Face Landmarker installed nahi hai — download "
        "Teji GO ke bina nahi hoga (DOWNLOADS_NEEDED dekho)")

    def sample(self) -> None:
        return None


# --- serious topic --------------------------------------------------------

_SERIOUS = re.compile(
    r"(?i)\b(?:karz|udhaar|loan|debt|notice|rent|kiraya|bankrupt|"
    r"hospital|bimaari|bimari|report kharab|cancer|heart attack|"
    r"maut|death|passed away|mar gaya|mar gayi|funeral|"
    r"court|police|jail|case darj|accident|chot|injury|"
    r"repossession|bailiff|eviction|paise khatm|salary nahi|"
    r"naukri gayi|job lost|fired)\b")


def is_serious_topic(text: str) -> bool:
    return bool(text and _SERIOUS.search(text))


# --- style router ----------------------------------------------------------

@dataclass(frozen=True)
class StyleDecision:
    style: str               # neutral/happy/stressed/serious/tired/serious_calm
    shift_applied: bool
    voice_affect: str
    voice_confidence: float
    face_affect: str | None
    serious_override: bool
    warmth_delta: float      # -0.15..+0.15, subtle hi rahega
    pace_factor: float       # 0.92..1.05
    humor_level: float       # 0..0.5
    filler_allowed: bool
    brevity: str             # normal/short
    reason: str


# Subtle mirror table: (warmth, pace, humor, filler, brevity)
_STYLE = {
    "neutral": (0.0, 1.0, 0.2, True, "normal"),
    "happy": (0.15, 1.03, 0.5, True, "normal"),
    "stressed": (0.10, 0.94, 0.0, False, "short"),   # shaant, tez nahi
    "serious": (0.05, 0.96, 0.0, False, "normal"),
    "tired": (0.10, 0.95, 0.1, True, "short"),
    "serious_calm": (0.08, 0.95, 0.0, False, "normal"),
}


def route_style(sig: ProsodySignals,
                face: FaceAffectSignal | None = None,
                baseline: ProsodyBaseline | None = None,
                topic_text: str = "",
                serious_topic: bool = False) -> StyleDecision:
    """Dono signal agree karein tabhi shift. Serious topic sab par
    bhaari: humor/filler OFF, style serious_calm."""
    reading = classify_prosody(sig, baseline)
    serious = serious_topic or is_serious_topic(topic_text)
    face_affect = face.affect if face else None

    if serious:
        style, shift, reason = "serious_calm", True, "serious-topic override"
    elif face is None:
        style, shift = "neutral", False
        reason = "face signal nahi — akeli awaaz par shift nahi"
    elif face.affect != reading.affect or reading.affect == "neutral":
        style, shift = "neutral", False
        reason = "voice/face agree nahi — neutral style"
    elif (face.confidence < MIN_FACE_CONFIDENCE
          or reading.confidence < MIN_VOICE_CONFIDENCE):
        style, shift = "neutral", False
        reason = "confidence kam — neutral style"
    else:
        style, shift = reading.affect, True
        reason = "voice+face agree — subtle shift"

    warmth, pace, humor, filler, brevity = _STYLE[style]
    return StyleDecision(
        style=style, shift_applied=shift,
        voice_affect=reading.affect,
        voice_confidence=round(reading.confidence, 3),
        face_affect=face_affect, serious_override=serious,
        warmth_delta=warmth, pace_factor=pace, humor_level=humor,
        filler_allowed=filler, brevity=brevity, reason=reason)


def style_addendum(decision: StyleDecision) -> str:
    """Voice system prompt ke liye ek line. Emotion ka naam kabhi
    nahi — sirf apna andaaz badlo, user ko label mat karo."""
    bits = {
        "neutral": "Keep your usual warm, simple tone.",
        "happy": "Match the light energy a little: slightly warmer, "
                 "a touch quicker, gentle humor is fine.",
        "stressed": "Slow down a little, keep it calm, short and "
                    "clear. No humor, no filler words.",
        "serious": "Keep it steady and plain. No humor, no filler words.",
        "tired": "Keep it gentle and short, easy to follow.",
        "serious_calm": "This topic is serious: calm and plain, "
                        "no humor, no filler words, no jokes.",
    }
    return (bits[decision.style] +
            " Never name or guess the user's emotion or mood — "
            "never say they sound sad, stressed, tired or happy; "
            "just adjust your own tone quietly.")


# --- guard: kabhi "tum dukhi ho" nahi --------------------------------------

_FORBIDDEN = re.compile(
    r"(?i)(?:tum|aap|tu)\s+(?:\w+\s+){0,2}?"
    r"(?:dukhi|pareshan|thake|thaka|udaas|gussa|tension me)\b"
    r"|(?:lagta hai|lag rahe|lag raha)[^.]{0,30}"
    r"(?:dukhi|pareshan|thake|udaas)\b"
    r"|you\s+(?:sound|seem|look)\s+"
    r"(?:sad|stressed|tired|upset|angry|happy|down)\b")


def contains_forbidden_affect_claim(text: str) -> bool:
    """Reply bahar jaane se pehle guard: user ki emotion ka dawa hai
    to True — aisi line kabhi boli nahi jayegi."""
    return bool(text and _FORBIDDEN.search(text))


# --- spot-check (synthetic, honest label) ----------------------------------

def spot_check(cases, baseline: ProsodyBaseline | None = None) -> dict:
    """Fixture par accuracy — SYNTHETIC vectors hain, real accuracy
    ka dawa nahi. Label hamesha saath."""
    correct = 0
    misses = []
    for case in cases:
        sig = ProsodySignals(
            pitch_hz=case["pitch_hz"],
            pitch_range_st=case["pitch_range_st"],
            energy_rms=case["energy_rms"], rate_wpm=case["rate_wpm"],
            pause_ratio=case["pause_ratio"])
        got = classify_prosody(sig, baseline).affect
        if got == case["expected"]:
            correct += 1
        else:
            misses.append({"id": case.get("id"), "expected":
                           case["expected"], "got": got})
    total = len(cases)
    return {"correct": correct, "total": total,
            "accuracy": correct / total if total else 0.0,
            "misses": misses, "label": ACCURACY_LABEL}
