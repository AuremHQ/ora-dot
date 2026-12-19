"""WAKE v2 + VISUAL VAD gate (VOICE+VISION pack v1.2, V2 lane,
Teji GO 2026-12-18 15:56 EST).

Chain: mic/STT transcript + confidence + speech-burst length
  -> phrase check (hey/okay/hello dot; bare "dot" banned)
  -> two-factor check (confidence AND ~0.5 s burst, neither alone)
  -> presence gate (interface; fixture until a real sensor lands)
  -> visual VAD (interface; lip-motion confirm/deny)
  -> WakeDecision the voice loop can act on.

Honesty rules, enforced here and in tests/test_wake_v2.py:
- "hey dog" (and dog/dogs/doggy/doctor near-misses) never wakes Dot.
- No visual signal -> mode "voice-only" + flag, never a faked confirm.
  The real camera engine (MediaPipe face landmarks) needs a separate
  download GO; this module ships the interface + fixtures only.
- Camera defaults ON only when the privacy suite passes in full;
  otherwise OFF. No partial pass.
- Missing confidence/burst is a reject with a named reason, never a
  guessed value.

This module is pure stdlib and side-effect free: wiring it to the
live mic/camera loop is the G7 real-voice step on the PC.
"""

from __future__ import annotations

import itertools
import random
import re
import statistics
from dataclasses import dataclass, field
from typing import Protocol

WAKE_PHRASES = ("hey dot", "okay dot", "hello dot")

# Two-factor thresholds. A spoken "hey dot" burst is ~0.5 s; the
# window allows slow/fast speakers but rejects clicks (<350 ms) and
# full sentences that merely contain the words (>1200 ms).
CONFIDENCE_THRESHOLD = 0.75
BURST_MIN_MS = 350
BURST_MAX_MS = 1200

# Lip-motion: mean absolute frame-to-frame change of mouth opening
# (normalised landmark units). Still mouth ~0; talking clears this.
LIP_MOTION_THRESHOLD = 0.01

# Every one must hold before the camera may default ON.
PRIVACY_CHECKS = (
    "frames_never_stored",
    "processing_local_only",
    "visible_camera_indicator",
    "user_can_disable_anytime",
    "no_face_recognition",
    "gate_fails_closed_to_off",
)

# Tokens glued to the name mean it is not a wake call ("hey dot com"
# is someone reading a domain, not calling Dot).
_GLUED_SUFFIXES = {"com", "net", "org", "io", "ai"}


@dataclass(frozen=True)
class PresenceSignal:
    """present: True / False / None (unknown — say so, don't guess)."""

    present: bool | None
    source: str = "unknown"


@dataclass(frozen=True)
class VisualSignal:
    """verdict: "confirm" (lips moving with the voice), "deny" (lips
    still — TV / another room), or "unavailable" (no camera/engine)."""

    verdict: str
    source: str = "unknown"
    lip_motion: float | None = None


class PresenceGate(Protocol):
    def check(self) -> PresenceSignal: ...


class VisualVad(Protocol):
    def confirm(self, window_ms: int) -> VisualSignal: ...


@dataclass(frozen=True)
class WakeDecision:
    accepted: bool
    reason: str
    phrase: str | None = None
    command: str = ""
    mode: str = "voice-only"  # or "voice+vision" on a real confirm
    flags: tuple[str, ...] = field(default_factory=tuple)


def _tokens(transcript: str) -> list[str]:
    return re.findall(r"[a-z']+", transcript.lower())


class WakeGate:
    """Decide one candidate utterance. Presence/visual are optional
    interfaces; absent ones degrade honestly (flags), never fake."""

    def __init__(
        self,
        presence: PresenceGate | None = None,
        visual: VisualVad | None = None,
        confidence_threshold: float = CONFIDENCE_THRESHOLD,
    ) -> None:
        self._presence = presence
        self._visual = visual
        self._threshold = confidence_threshold

    def decide(
        self,
        transcript: str,
        confidence: float | None,
        burst_ms: int | None,
    ) -> WakeDecision:
        tokens = _tokens(transcript or "")
        if not tokens:
            return WakeDecision(False, "empty_transcript")
        if tokens[0] == "dot":
            return WakeDecision(False, "bare_dot_banned")
        phrase = None
        for candidate in WAKE_PHRASES:
            words = candidate.split()
            if tokens[: len(words)] == words:
                phrase = candidate
                rest = tokens[len(words):]
                break
        if phrase is None:
            return WakeDecision(False, "no_wake_phrase")
        if rest and rest[0] in _GLUED_SUFFIXES:
            return WakeDecision(False, "phrase_glued_to_suffix", phrase=phrase)

        # Two-factor: confidence AND burst. Neither alone wakes Dot.
        if confidence is None or confidence < self._threshold:
            return WakeDecision(False, "low_confidence", phrase=phrase)
        if burst_ms is None:
            return WakeDecision(False, "burst_missing", phrase=phrase)
        if burst_ms < BURST_MIN_MS:
            return WakeDecision(False, "burst_too_short", phrase=phrase)
        if burst_ms > BURST_MAX_MS:
            return WakeDecision(False, "burst_too_long", phrase=phrase)

        flags: list[str] = []

        # Presence: a definite "nobody there" blocks; unknown is
        # flagged and passes (voice-only honesty, not a fake yes).
        present = self._presence.check().present if self._presence else None
        if present is False:
            return WakeDecision(False, "presence_absent", phrase=phrase)
        if present is None:
            flags.append("presence_unknown")

        # Visual VAD: deny blocks (TV voice, lips still); confirm
        # upgrades the mode; unavailable stays honest voice-only.
        mode = "voice-only"
        signal = self._visual.confirm(burst_ms) if self._visual else None
        if signal is not None and signal.verdict == "deny":
            return WakeDecision(False, "visual_deny", phrase=phrase)
        if signal is not None and signal.verdict == "confirm":
            mode = "voice+vision"
        else:
            flags.append("visual_unavailable")

        return WakeDecision(
            True,
            "wake",
            phrase=phrase,
            command=" ".join(rest),
            mode=mode,
            flags=tuple(flags),
        )


def lip_motion_score(frames: list[tuple[float, float]]) -> float:
    """Fixture scorer over (upper_lip_y, lower_lip_y) landmark pairs.

    Mean absolute change of mouth opening between consecutive frames.
    A real MediaPipe adapter feeds the same shape; no download here.
    """
    if len(frames) < 2:
        return 0.0
    openings = [abs(lower - upper) for upper, lower in frames]
    deltas = [abs(b - a) for a, b in itertools.pairwise(openings)]
    return statistics.fmean(deltas)


def evaluate_privacy_suite(checks: dict[str, bool]) -> bool:
    """Pass only when every named check is explicitly True."""
    return all(checks.get(name) is True for name in PRIVACY_CHECKS)


def camera_default_on(privacy_suite_passed: bool) -> bool:
    """Camera defaults ON only on a full privacy-suite pass."""
    return privacy_suite_passed is True


def run_soak_fixture(seed: int = 20261218) -> dict:
    """Deterministic synthetic 30-minute room, no downloads.

    Mixes true wakes with the named traps (hey dog, bare dot, TV
    speech carrying the phrase at low confidence / long burst, clicks)
    and reports false wakes. This proves the gate logic only; real
    room acoustics are the G7 PC proof.
    """
    rng = random.Random(seed)
    gate = WakeGate()
    events: list[tuple[str, dict]] = []

    for _ in range(30):  # true wakes, ~1 per minute
        events.append(("true", {
            "transcript": rng.choice(WAKE_PHRASES),
            "confidence": rng.uniform(0.80, 0.99),
            "burst_ms": rng.randint(420, 800),
        }))
    for _ in range(20):  # hey dog family, high confidence
        events.append(("hey_dog", {
            "transcript": rng.choice(
                ["hey dog", "okay dog", "hello doggy", "hey dogs"]),
            "confidence": rng.uniform(0.85, 0.99),
            "burst_ms": rng.randint(420, 700),
        }))
    for _ in range(20):  # bare dot in conversation
        events.append(("bare_dot", {
            "transcript": rng.choice(["dot", "dot suno", "dot lagao"]),
            "confidence": rng.uniform(0.85, 0.99),
            "burst_ms": rng.randint(300, 600),
        }))
    for _ in range(30):  # TV speech: phrase buried in a long burst,
        # or low STT confidence — two-factor must hold both ways
        if rng.random() < 0.5:
            events.append(("tv", {
                "transcript": "hey dot", "confidence": rng.uniform(0.80, 0.95),
                "burst_ms": rng.randint(2000, 5000)}))
        else:
            events.append(("tv", {
                "transcript": "hey dot", "confidence": rng.uniform(0.30, 0.70),
                "burst_ms": rng.randint(420, 700)}))
    for _ in range(20):  # clicks / coughs misheard at high confidence
        events.append(("click", {
            "transcript": "hey dot", "confidence": rng.uniform(0.85, 0.99),
            "burst_ms": rng.randint(40, 200)}))

    rng.shuffle(events)
    metrics = {
        "duration_s": 1800,
        "events_total": len(events),
        "true_wakes_total": 0,
        "true_wakes_accepted": 0,
        "false_wakes": 0,
        "hey_dog_events": 0,
        "bare_dot_events": 0,
        "tv_speech_events": 0,
    }
    for kind, kwargs in events:
        accepted = gate.decide(**kwargs).accepted
        if kind == "true":
            metrics["true_wakes_total"] += 1
            metrics["true_wakes_accepted"] += int(accepted)
        else:
            metrics["false_wakes"] += int(accepted)
            key = {"hey_dog": "hey_dog_events", "bare_dot": "bare_dot_events",
                   "tv": "tv_speech_events"}.get(kind)
            if key:
                metrics[key] += 1
    metrics["false_wakes_per_hour"] = metrics["false_wakes"] * 2.0
    return metrics
