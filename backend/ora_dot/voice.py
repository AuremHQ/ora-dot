"""Live-voice barge-in: two-stage energy-gated interrupt (Lane 5).

Implements the fallback design from the Nov 23 voice V1 interrupt
report (``ora-dot-voice-v1-interrupt-report-2026-11-23.md``):

- Stage 1 — fast energy gate (cheap, always on): while Dot is
  speaking, every mic frame is compared against the expected echo
  level (playback reference RMS x calibrated echo gain). If the mic
  is clearly louder than the echo estimate (+6 dB margin, 2
  consecutive 20 ms frames), Dot's speech is stopped AT ONCE
  (flush). No keyword is needed for the stop.
- Stage 2 — KWS/VAD confirm: with Dot silent, the buffered mic
  audio is checked by a pluggable keyword detector. A real
  interrupt word keeps Dot in listening mode; a cough/clap resumes
  Dot's speech.

Why two stages: the spike proved VAD detection alone is ~1.9 s
(median) and a keyword spotter cannot hear "Ruko" through
overlapping Dot speech even at +6 dB SNR — but it hears it fine
once Dot is silent (3/3 on the residual). Stopping first on
energy, then confirming on clean audio, is the only design that
gets the stop fast. The trigger word itself takes ~700 ms to say,
so the old "onset -> physical silence p95 <= 200 ms" target cannot
be met as written; what this module CAN promise is measured in
:func:`measure_barge_in_latency` — onset -> stop *issued* in
tens of ms. Physical silence (speaker flush on the PC) is NOT
measured here and needs the live-mic demo with Teji at the mic.

All local/offline, stdlib only (no numpy, no sherpa-onnx in this
tree). The keyword detector is a plug-in: :class:`NullDetector`
(always "not a keyword", safe default) ships here; the real KWS
(sherpa-onnx zipformer, threshold 0.10 per the V1 report) plugs in
on the PC behind the :class:`KeywordDetector` protocol.

Integration point (NOT wired here — no live audio path exists on
the VM): the audio loop calls ``controller.feed_mic()`` with each
mic frame plus the playback reference RMS, passes
``on_stop`` = flush playback + ``Run.request_stop()`` (see
``runs.py`` / ``POST /api/chat/runs/{id}/stop``), ``on_resume`` =
resume playback, and ``on_confirmed`` = enter listening mode.
"""

from __future__ import annotations

import contextlib
import math
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

__all__ = [
    "BargeInController",
    "EnergyGate",
    "KeywordDetector",
    "LatencyResult",
    "NullDetector",
    "constant_frame",
    "measure_barge_in_latency",
    "pcm16_rms",
]

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 320 samples / frame

# Calibrated on the PC (V1 report, Phase B echo calibration):
# the mic hears Dot's own speech ~28 dB below the playback
# reference level.
DEFAULT_ECHO_GAIN = 0.0388
# +6 dB margin: mic must be ~2x the expected echo to trip.
DEFAULT_MARGIN_DB = 6.0
# Absolute floor: below this the mic is room noise, never a voice
# (~-46 dBFS). Prevents trips when Dot is quiet.
DEFAULT_MIN_MIC_RMS = 0.005
# Consecutive above-threshold frames required before tripping:
# one stray frame (a click) must not stop Dot.
DEFAULT_CONSECUTIVE_FRAMES = 2
# Mic audio buffered for stage-2 confirm, in seconds.
CONFIRM_BUFFER_SECONDS = 2.0


def pcm16_rms(frame: bytes) -> float:
    """RMS amplitude of 16-bit little-endian PCM mono, 0.0–1.0.

    A trailing odd byte is ignored; an empty frame is silence (0.0).
    """
    n = len(frame) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", frame[: n * 2])
    total = 0.0
    for s in samples:
        v = s / 32768.0
        total += v * v
    return math.sqrt(total / n)


def constant_frame(rms: float, sample_rate: int = SAMPLE_RATE,
                   frame_ms: int = FRAME_MS) -> bytes:
    """Deterministic PCM frame at a constant amplitude (= its RMS).

    Test/probe helper: a flat signal whose RMS is exactly ``rms``.
    """
    n = sample_rate * frame_ms // 1000
    amp = max(-1.0, min(1.0, rms))
    value = round(amp * 32767)
    return struct.pack(f"<{n}h", *([value] * n))


class KeywordDetector(Protocol):
    """Stage-2 confirm: does this buffered mic audio contain an
    interrupt word ("ruko", "bas", "hey dot", ...)?"""

    def detect(self, audio: bytes, sample_rate: int) -> bool: ...


class NullDetector:
    """No KWS plugged in: nothing ever confirms.

    Safe default — a stop with no detector resumes Dot (stage 1
    still stopped the speech fast; the resume is the cost of a
    false stop, not a missed interrupt).
    """

    def detect(self, audio: bytes, sample_rate: int) -> bool:
        return False


@dataclass
class EnergyGate:
    """Stage 1: fast energy gate over mic frames.

    Trips when the mic RMS exceeds the expected echo level
    (``echo_rms * echo_gain``) by ``margin_db`` for
    ``consecutive`` frames in a row, and the mic is above the
    absolute noise floor.
    """

    margin_db: float = DEFAULT_MARGIN_DB
    consecutive: int = DEFAULT_CONSECUTIVE_FRAMES
    echo_gain: float = DEFAULT_ECHO_GAIN
    min_mic_rms: float = DEFAULT_MIN_MIC_RMS
    sample_rate: int = SAMPLE_RATE
    frame_ms: int = FRAME_MS
    frames_seen: int = 0
    trips: int = 0
    _above: int = field(default=0, init=False, repr=False)

    @property
    def margin_ratio(self) -> float:
        """Amplitude ratio for the margin (6 dB -> ~1.995x)."""
        return 10.0 ** (self.margin_db / 20.0)

    def threshold_for(self, echo_rms: float) -> float:
        """Mic RMS that trips the gate for this echo level."""
        return max(echo_rms * self.echo_gain * self.margin_ratio,
                   self.min_mic_rms)

    def feed(self, mic_frame: bytes, echo_rms: float) -> bool:
        """Feed one mic frame; True the moment the gate trips."""
        self.frames_seen += 1
        mic_rms = pcm16_rms(mic_frame)
        if mic_rms >= self.threshold_for(echo_rms):
            self._above += 1
            if self._above >= self.consecutive:
                self._above = 0
                self.trips += 1
                return True
            return False
        self._above = 0
        return False

    def reset(self) -> None:
        self._above = 0


# --- two-stage controller -------------------------------------------------

# States: idle (Dot not speaking) -> speaking -> confirming
# (stopped, waiting on stage 2) -> listening (confirmed) or back
# to speaking (false stop, resumed).
STATE_IDLE = "idle"
STATE_SPEAKING = "speaking"
STATE_CONFIRMING = "confirming"
STATE_LISTENING = "listening"


@dataclass
class BargeInController:
    """Two-stage barge-in state machine.

    ``on_stop`` is called the moment stage 1 trips (flush playback
    + cancel the run); ``on_resume`` when stage 2 rejects the stop
    (false alarm — cough/clap); ``on_confirmed`` when stage 2
    confirms a real interrupt word. All callbacks are optional and
    synchronous; a callback raising is swallowed so a bad hook can
    never break the audio loop (the failure is counted).
    """

    gate: EnergyGate = field(default_factory=EnergyGate)
    on_stop: Callable[[], None] | None = None
    on_resume: Callable[[], None] | None = None
    on_confirmed: Callable[[], None] | None = None
    state: str = STATE_IDLE
    stops: int = 0
    confirmed: int = 0
    resumed: int = 0
    callback_errors: int = 0
    _confirm_buffer: bytearray = field(default_factory=bytearray,
                                       init=False, repr=False)

    @property
    def _confirm_capacity(self) -> int:
        frames = int(CONFIRM_BUFFER_SECONDS * 1000 / self.gate.frame_ms)
        return frames * FRAME_SAMPLES * 2

    def _call(self, cb: Callable[[], None] | None) -> None:
        if cb is None:
            return
        # A raising hook is counted, not fatal — the audio loop
        # must keep running even if a hook is broken. The hook is
        # an arbitrary caller-supplied callback, so its failure
        # modes are unbounded by construction; the flag records
        # whether it ran clean so the failure is still counted.
        succeeded = False
        with contextlib.suppress(Exception):
            cb()
            succeeded = True
        if not succeeded:
            self.callback_errors += 1

    def start_speaking(self) -> None:
        """Dot started a reply: the gate is live from now on."""
        self.state = STATE_SPEAKING
        self.gate.reset()
        self._confirm_buffer.clear()

    def finish_speaking(self) -> None:
        """Dot's reply ended naturally: no interrupt possible."""
        self.state = STATE_IDLE
        self.gate.reset()
        self._confirm_buffer.clear()

    def feed_mic(self, mic_frame: bytes, echo_rms: float) -> dict | None:
        """Feed one mic frame. Returns an event dict on a stage-1
        trip, else None. While confirming, frames are buffered for
        stage 2 instead of being gated."""
        if self.state == STATE_CONFIRMING:
            room = self._confirm_capacity - len(self._confirm_buffer)
            if room > 0:
                self._confirm_buffer += mic_frame[:room]
            return None
        if self.state != STATE_SPEAKING:
            return None
        if self.gate.feed(mic_frame, echo_rms):
            self.stops += 1
            self.state = STATE_CONFIRMING
            self._confirm_buffer.clear()
            self._call(self.on_stop)
            return {
                "event": "stopped",
                "state": self.state,
                "stops": self.stops,
            }
        return None

    def confirm(self, detector: KeywordDetector | None = None) -> dict:
        """Stage 2: check the buffered mic audio for an interrupt
        word. Confirmed -> listening; rejected (or no detector) ->
        resume Dot. Only valid while confirming."""
        if self.state != STATE_CONFIRMING:
            return {"confirmed": False, "reason": "not_confirming",
                    "state": self.state}
        audio = bytes(self._confirm_buffer)
        self._confirm_buffer.clear()
        hit = False
        if detector is not None:
            # A broken detector never kills the turn: fall back
            # to no confirmation, and count the failure.
            succeeded = False
            with contextlib.suppress(ValueError, RuntimeError, OSError):
                hit = bool(detector.detect(audio, self.gate.sample_rate))
                succeeded = True
            if not succeeded:
                self.callback_errors += 1
                hit = False
        if hit:
            self.confirmed += 1
            self.state = STATE_LISTENING
            self._call(self.on_confirmed)
            return {"confirmed": True, "state": self.state,
                    "audio_bytes": len(audio)}
        self.resumed += 1
        self.state = STATE_SPEAKING
        self.gate.reset()
        self._call(self.on_resume)
        return {"confirmed": False, "reason": "no_keyword",
                "state": self.state, "audio_bytes": len(audio)}

    def status(self) -> dict:
        return {
            "state": self.state,
            "stops": self.stops,
            "confirmed": self.confirmed,
            "resumed": self.resumed,
            "callback_errors": self.callback_errors,
            "frames_seen": self.gate.frames_seen,
            "gate_trips": self.gate.trips,
        }


# --- latency measurement --------------------------------------------------

@dataclass
class LatencyResult:
    """Measured onset -> stop-issued latency on synthetic audio.

    ``decision_audio_ms`` is audio-time: how much mic audio had to
    arrive before the gate tripped (``consecutive`` frames). This is
    the dominant term and is exact, not wall-clock dependent.
    ``stop_callback_wall_ms`` is the wall-clock cost of the stop
    path itself (tripping feed + ``on_stop`` callback).
    ``onset_to_stop_ms`` is their sum — the honest "onset -> stop
    issued" number. Physical silence (speaker flush on the PC) is
    NOT included: it can only be measured with a live mic.
    """

    decision_audio_ms: float
    stop_callback_wall_ms: float
    onset_to_stop_ms: float
    frames_to_trip: int
    reps: int
    median_wall_ms: float
    p95_wall_ms: float

    def as_dict(self) -> dict:
        return {
            "decision_audio_ms": self.decision_audio_ms,
            "stop_callback_wall_ms": self.stop_callback_wall_ms,
            "onset_to_stop_ms": self.onset_to_stop_ms,
            "frames_to_trip": self.frames_to_trip,
            "reps": self.reps,
            "median_wall_ms": self.median_wall_ms,
            "p95_wall_ms": self.p95_wall_ms,
            "target_ms": 200,
            "target_met_decision_only": self.onset_to_stop_ms < 200,
            "note": ("Decision latency only. Physical silence "
                     "(speaker flush) unmeasured on the VM; live-mic "
                     "demo with Teji still owed."),
        }


def measure_barge_in_latency(
    gate: EnergyGate | None = None,
    reps: int = 20,
    silence_frames: int = 10,
    burst_rms: float = 0.3,
    echo_rms: float = 0.2,
) -> LatencyResult:
    """Measure the two-stage stop latency on synthetic PCM.

    Stream: ``silence_frames`` of Dot-only speech (mic at the echo
    level — must NOT trip), then a loud burst (a human interrupting)
    until the gate trips. The burst starts at a known frame, so the
    audio-time from onset to trip is exact. Wall-clock per tripping
    feed is timed with ``perf_counter_ns`` over ``reps`` runs.
    """
    gate = gate or EnergyGate()
    frame_ms = gate.frame_ms
    # Dot-only: mic hears exactly the expected echo — below the
    # +6 dB margin, so the gate must stay shut.
    dot_frame = constant_frame(echo_rms * gate.echo_gain,
                               gate.sample_rate, frame_ms)
    burst_frame = constant_frame(burst_rms, gate.sample_rate, frame_ms)
    walls: list[float] = []
    frames_to_trip = 0
    for _ in range(reps):
        probe_gate = EnergyGate(
            margin_db=gate.margin_db, consecutive=gate.consecutive,
            echo_gain=gate.echo_gain, min_mic_rms=gate.min_mic_rms,
            sample_rate=gate.sample_rate, frame_ms=gate.frame_ms)
        stopped = [False]

        def _on_stop(stopped=stopped) -> None:
            stopped[0] = True

        ctl = BargeInController(gate=probe_gate, on_stop=_on_stop)
        ctl.start_speaking()
        for _ in range(silence_frames):
            assert ctl.feed_mic(dot_frame, echo_rms) is None
        tripped_at = None
        for i in range(50):
            t_feed = time.perf_counter_ns()
            event = ctl.feed_mic(burst_frame, echo_rms)
            if event is not None:
                tripped_at = i
                walls.append((time.perf_counter_ns() - t_feed) / 1e6)
                break
        assert tripped_at is not None, "gate never tripped on loud burst"
        assert stopped[0], "on_stop callback did not fire"
        frames_to_trip = tripped_at + 1
    walls.sort()
    median_wall = walls[len(walls) // 2]
    p95_wall = walls[min(len(walls) - 1, int(len(walls) * 0.95))]
    decision_audio_ms = frames_to_trip * frame_ms
    return LatencyResult(
        decision_audio_ms=float(decision_audio_ms),
        stop_callback_wall_ms=median_wall,
        onset_to_stop_ms=decision_audio_ms + median_wall,
        frames_to_trip=frames_to_trip,
        reps=reps,
        median_wall_ms=median_wall,
        p95_wall_ms=p95_wall,
    )
