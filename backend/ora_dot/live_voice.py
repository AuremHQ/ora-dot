"""Live full-duplex voice conversation (lane I — Dot v2 2.3, 2.4, 2.8, 2.10).

One spoken conversation with Dot: the user talks, Dot answers by voice,
and the user can interrupt Dot mid-sentence. The pieces:

- :class:`LiveVoiceSession` — the state machine (listening -> thinking
  -> speaking -> confirming -> listening). It owns a
  :class:`~ora_dot.voice.BargeInController` (the two-stage energy-gated
  barge-in from ``voice.py``), an energy endpoint detector (when the
  user has finished an utterance), and the per-turn latency record.
  It is transport-free: the WebSocket handler in ``api`` feeds it mic
  frames and drains its event queue; the agent turn itself arrives as
  an injected ``run_chat_fn`` so this module never imports the agent.
- Engine protocols :class:`SpeechToText` / :class:`TextToSpeech` — the
  contract lane E's local engines (whisper.cpp STT, Piper TTS) plug
  into via :func:`register_engines`. Until then the default engines
  are :class:`UnavailableSTT` / :class:`UnavailableTTS`, which raise
  :class:`EngineUnavailable` with a plain reason instead of faking
  audio. No voice audio ever leaves the PC: there is no cloud call
  anywhere in this module, and the browser's cloud speech services
  are NOT used for live conversation (push-to-talk still uses them
  and says so in the pane).
- :class:`LatencyTracker` + ``voice_latency_turns`` (DB, v12) — the
  published voice-latency numbers for 2.8: utterance-end -> first
  audio, split into STT / think / first-TTS-chunk, with p50/p95.
- Voice turns go through the SAME agent path as text chat
  (:func:`ora_dot.agent.run_chat_async` with a short voice addendum,
  see :func:`voice_system_addendum`), so the user's saved
  instructions and approved memory apply to voice exactly as they do
  to text (2.10). The temperature is NOT touched here — the sampling
  lock the truthfulness lane owns stays as it is; voice uses the same
  adapter call as text.

What this module does NOT do (other lanes own it):
- Voice recording / capture / store / replay — mic audio is buffered
  only for the current utterance and the 2 s barge-in confirm window,
  then dropped. Nothing is written to disk.
- The STT/TTS engines themselves (lane E), the wake word, or the
  push-to-talk hotkey (lane D).

Honest limits, stated where they are measured:
- Barge-in "onset -> stop issued" is measured on synthetic audio by
  ``voice.measure_barge_in_latency`` (decision audio + stop-callback
  wall time). Physical silence on a live mic is NOT measured here —
  the Nov 23 spike measured VAD detection alone at ~1.9 s median and
  onset -> physical silence at 2.54 s median / 8.02 s p95, because
  the mic array gates short bursts; the energy gate here stops Dot
  on loudness, not on a recognised word, which is why the decision
  is tens of ms. The live-mic demo with Teji is still the proof owed.
- Latency numbers measured with the engines available on this VM are
  labelled with the engine that produced them (see
  :data:`SPIKE_REFERENCE` and ``LatencyTracker.measured_with``).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import math
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from . import speaker_recognition, voice_affect, voice_choreo, voice_task_loop
from .audit import now_iso
from .database import Database
from .voice import (
    SAMPLE_RATE,
    BargeInController,
    KeywordDetector,
    pcm16_rms,
)

__all__ = [
    "SPIKE_REFERENCE",
    "EngineUnavailable",
    "LatencyTracker",
    "LiveVoiceHub",
    "LiveVoiceSession",
    "SpeechToText",
    "TextToSpeech",
    "TurnLatency",
    "UnavailableSTT",
    "UnavailableTTS",
    "UtteranceDetector",
    "contains_interrupt_word",
    "engines_available",
    "get_engines",
    "load_turn_stats",
    "percentile",
    "record_turn_latency",
    "register_engines",
    "speakable_text",
    "voice_system_addendum",
]

# --- targets (v2 2.4 / 2.8) -------------------------------------------------
# First useful audio (utterance end -> first TTS audio chunk) target.
FIRST_AUDIO_TARGET_MS = 1200.0
# Barge-in decision target (onset -> stop issued), same as voice.py.
BARGE_IN_TARGET_MS = 200.0

# --- spike reference (Nov 23, 2026, live-voice spike on Teji's PC) --------
# Static, labelled, and never presented as this build's numbers: the
# spike measured the OLD path (VAD-only interrupt, browser-less
# engines). They are the baseline the new loop has to beat, and the
# reason the design stops on energy first and confirms second.
SPIKE_REFERENCE = {
    "source": "ora-dot-live-voice-spike-report.md (Nov 23, 2026, PC)",
    "barge_in_onset_to_physical_silence_ms": {
        "median": 2540, "p95": 8020,
        "note": "VAD-only path; bottleneck was VAD detection (~1.9 s median)",
    },
    "llm_first_token_ms": {
        "qwen3:8b_warm": "6224-12925", "qwen3:1.7b_warm": "~1975",
        "note": "warm first token alone already exceeds the 1.2 s target",
    },
    "self_conversation_false_turns_per_5min": "8-37",
    "tts_engines_working": "0 of 3",
}


# --- engine protocols (lane E plug point) ----------------------------------

class EngineUnavailable(RuntimeError):
    """No speech engine is installed for this direction yet.

    Raised instead of faking audio: a live conversation without an
    engine is honestly unavailable, not silently text-only.
    """


class SpeechToText(Protocol):
    """Local speech recognition. Audio stays on the PC."""

    engine_name: str

    def transcribe(self, audio: bytes, sample_rate: int,
                   language: str) -> str:
        """PCM16 mono audio -> transcript text. Raises
        EngineUnavailable when no engine is installed."""
        ...


class TextToSpeech(Protocol):
    """Local speech synthesis. Audio stays on the PC."""

    engine_name: str

    def synthesize(self, text: str, voice: str,
                   language: str) -> Iterator[bytes]:
        """Speakable text -> PCM16 mono 16 kHz chunks, streamed as
        they are produced (first chunk as early as possible — it is
        what the first-audio latency measures). Raises
        EngineUnavailable when no engine is installed."""
        ...


class UnavailableSTT:
    """No STT engine installed (the state until lane E lands)."""

    engine_name = "none (no local STT installed)"

    def transcribe(self, audio: bytes, sample_rate: int,
                   language: str) -> str:
        raise EngineUnavailable(
            "No local speech-recognition engine is installed yet — "
            "live conversation needs whisper.cpp (lane E). Audio is "
            "never sent to a cloud service instead.")


class UnavailableTTS:
    """No TTS engine installed (the state until lane E lands)."""

    engine_name = "none (no local TTS installed)"

    def synthesize(self, text: str, voice: str,
                   language: str) -> Iterator[bytes]:
        raise EngineUnavailable(
            "No local speech-synthesis engine is installed yet — "
            "live conversation needs Piper (lane E). Audio is never "
            "sent to a cloud service instead.")
        yield b""  # keeps this a generator function


# Module-level engine pair. Lane E replaces it with the real local
# engines by calling register_engines(); nothing else in this module
# (or the API layer) needs to change when that happens.
_ENGINES: tuple[SpeechToText, TextToSpeech] = (
    UnavailableSTT(), UnavailableTTS())
_ENGINES_LOCK = threading.Lock()


def register_engines(stt: SpeechToText, tts: TextToSpeech) -> None:
    """Plug the local engines in (lane E). Both at once — a half
    conversation (STT without TTS) is never advertised as live."""
    global _ENGINES
    with _ENGINES_LOCK:
        _ENGINES = (stt, tts)


def get_engines() -> tuple[SpeechToText, TextToSpeech]:
    with _ENGINES_LOCK:
        return _ENGINES


def engines_available() -> bool:
    stt, tts = get_engines()
    return not isinstance(stt, UnavailableSTT) and not isinstance(
        tts, UnavailableTTS)


# --- interrupt words (stage 2 confirm) -------------------------------------

# Words that confirm a barge-in ("Ruko, English mein batao"). Matched
# on whole words of the transcript, never substrings ("bas" must not
# fire inside "basically" — the spike's false-trigger lesson).
INTERRUPT_WORDS = frozenset({
    "ruko", "ruk", "bas", "stop", "chup", "wait", "halt",
})
INTERRUPT_PHRASES = ("hey dot", "ek minute", "ruko zara",
                     "one minute", "wait a moment", "hold on")


def contains_interrupt_word(transcript: str) -> bool:
    """True when the transcript contains an interrupt word/phrase."""
    text = (transcript or "").lower()
    if not text.strip():
        return False
    words = set(re.findall(r"[a-z\u0900-\u097f]+", text))
    if words & INTERRUPT_WORDS:
        return True
    return any(p in text for p in INTERRUPT_PHRASES)


class TranscriptDetector(KeywordDetector):
    """Stage-2 detector that answers from an already-made transcript
    instead of re-running audio: the confirm step transcribes the
    buffered audio once, then this detector applies the word list."""

    def __init__(self, transcript: str):
        self._hit = contains_interrupt_word(transcript)

    def detect(self, audio: bytes, sample_rate: int) -> bool:
        return self._hit


# --- speakable replies (2.10: voice sounds like a person) -------------------

_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_FMT_RE = re.compile(r"(\*\*|__|\*|_|`|#{1,6}\s?)")


def speakable_text(text: str) -> str:
    """Make model text speakable: strip markdown, links and URLs,
    collapse whitespace. The written reply is untouched — only the
    audio version is cleaned, so the chat history keeps the full
    text and the voice keeps the human sound (no "star star" read
    out, no URLs spelled aloud)."""
    out = (text or "")
    # Fenced code blocks become the word "code" — never read aloud.
    out = re.sub(r"```.*?```", " code ", out, flags=re.DOTALL)
    out = _MD_LINK_RE.sub(r"\1", out)
    out = _MD_FMT_RE.sub("", out)
    out = _URL_RE.sub("", out)
    # List markers are not words — "- one" must not be read as
    # "dash one".
    out = re.sub(r"(?m)^\s*[-*+]\s+", "", out)
    out = re.sub(r"(?m)^\s*\d+\.\s+", "", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def voice_system_addendum(reply_language: str, voice: str = "") -> str:
    """Short addendum appended to the agent's system prompt for voice
    turns ONLY. Text turns never see it. It keeps replies short and
    speakable and in the user's reply language, and it points at the
    saved instructions — which are already in the prompt via approved
    memory, so voice follows the same instructions as text (2.10).
    The sampling stays exactly as text chat uses it (temperature
    locked low by the truthfulness lane); this addendum changes words,
    never sampling."""
    lang_line = {
        "en": "Speak in English.",
        "hi": "Speak in Hindi.",
        "hinglish": "Speak in Hinglish — Hindi words in Roman letters, "
                    "the way the user speaks.",
    }.get(reply_language, "Speak in English.")
    return (
        "This is a SPOKEN reply — the user hears it, so keep it short "
        "and human: one to three short sentences, plain words, no "
        "markdown, no lists, no links, no code, no numbers spelled out "
        "as digits to be read aloud. "
        + lang_line +
        " Talk like a real person, warmly and simply — never like a "
        "robot reading a manual. Follow the user's saved instructions "
        "and approved memory exactly as you would in text chat."
    )


# --- utterance endpointing ---------------------------------------------------

class UtteranceDetector:
    """Energy endpointing: when has the user finished speaking?

    The Nov 23 spike ruled Smart Turn out (it does not discriminate:
    P(complete) 0.71-0.73 on everything) and settled on VAD + bounded
    silence of 2.5-3 s. This is the same idea without a model: speech
    starts when a frame is louder than room noise, the utterance ends
    after 1.5 s of quiet (shorter than the spike's bound, because the
    barge-in gate — not this detector — is what must be fast), with a
    30 s cap so a long monologue still turns. Noisy rooms will cut
    early or late; that is the honest limit of an energy detector,
    and the PC test plan measures it with real speech.
    """

    def __init__(self, speech_rms: float = 0.02,
                 silence_ms: int = 1500, min_speech_ms: int = 300,
                 max_utterance_ms: int = 30000,
                 frame_ms: int = 20):
        self.speech_rms = speech_rms
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_utterance_ms = max_utterance_ms
        self.frame_ms = frame_ms
        self._speaking = False
        self._quiet_ms = 0
        self._speech_ms = 0
        self._buffer = bytearray()

    def reset(self) -> None:
        self._speaking = False
        self._quiet_ms = 0
        self._speech_ms = 0
        self._buffer.clear()

    def feed(self, frame: bytes) -> str | None:
        """One 20 ms mic frame. Returns "speech_started",
        "utterance_end", or None. On "utterance_end" the buffered
        audio is available via :meth:`take_audio`."""
        rms = pcm16_rms(frame)
        if not self._speaking:
            if rms >= self.speech_rms:
                self._speaking = True
                self._speech_ms = self.frame_ms
                self._quiet_ms = 0
                self._buffer += frame
                return "speech_started"
            return None
        self._buffer += frame
        if rms >= self.speech_rms:
            self._speech_ms += self.frame_ms
            self._quiet_ms = 0
        else:
            self._quiet_ms += self.frame_ms
        if self._speech_ms >= self.min_speech_ms and (
                self._quiet_ms >= self.silence_ms
                or self._speech_ms >= self.max_utterance_ms):
            self._speaking = False
            return "utterance_end"
        return None

    @property
    def speech_ms(self) -> int:
        return self._speech_ms

    def take_audio(self) -> bytes:
        audio = bytes(self._buffer)
        self._buffer.clear()
        self._quiet_ms = 0
        self._speech_ms = 0
        return audio


# --- latency (2.8) ------------------------------------------------------------

def percentile(sorted_values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile of an already-sorted list."""
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, max(
        0, math.ceil(pct / 100.0 * len(sorted_values)) - 1))
    return sorted_values[idx]


@dataclass
class TurnLatency:
    """One voice turn, split so the slow part is visible: STT /
    think (model) / first TTS chunk. ``total_ms`` is utterance-end
    -> first audio — the number the 1.2 s target judges."""

    turn_id: str
    started_at: str
    stt_ms: float
    think_ms: float
    tts_first_ms: float
    total_ms: float
    barge_in: bool = False
    engine: str = "none"

    def as_dict(self) -> dict:
        return {
            "turn_id": self.turn_id,
            "started_at": self.started_at,
            "stt_ms": round(self.stt_ms, 1),
            "think_ms": round(self.think_ms, 1),
            "tts_first_ms": round(self.tts_first_ms, 1),
            "total_ms": round(self.total_ms, 1),
            "barge_in": self.barge_in,
            "engine": self.engine,
        }


@dataclass
class LatencyTracker:
    """Rolling per-turn latencies (in memory, last 100) plus the DB
    table for the published p95. ``measured_with`` names the engine
    every number came from — a p95 from the test engine is never
    presented as a PC number."""

    measured_with: str = "none (no engine)"
    _turns: list[TurnLatency] = field(default_factory=list)

    def record(self, turn: TurnLatency) -> None:
        self._turns.append(turn)
        self._turns = self._turns[-100:]

    def summary(self) -> dict:
        totals = sorted(t.total_ms for t in self._turns)
        firsts = sorted(t.tts_first_ms for t in self._turns)
        under = sum(1 for t in self._turns
                    if t.total_ms <= FIRST_AUDIO_TARGET_MS)
        return {
            "count": len(self._turns),
            "measured_with": self.measured_with,
            "target_ms": FIRST_AUDIO_TARGET_MS,
            "target_met_count": under,
            "p50_total_ms": percentile(totals, 50),
            "p95_total_ms": percentile(totals, 95),
            "p50_tts_first_ms": percentile(firsts, 50),
            "p95_tts_first_ms": percentile(firsts, 95),
            "turns": [t.as_dict() for t in self._turns[-10:]],
        }


def record_turn_latency(db: Database, turn: TurnLatency) -> None:
    """Persist one turn for the published p95 (table voice_latency_turns,
    migration v12). No audio, no transcript, no reply text — timings
    and the engine name only."""
    db.execute(
        "INSERT INTO voice_latency_turns (turn_id, started_at, stt_ms, "
        "think_ms, tts_first_ms, total_ms, barge_in, engine) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (turn.turn_id, turn.started_at, turn.stt_ms, turn.think_ms,
         turn.tts_first_ms, turn.total_ms, 1 if turn.barge_in else 0,
         turn.engine),
    )


def load_turn_stats(db: Database, limit: int = 200) -> dict:
    """Published latency from the stored turns (newest first)."""
    rows = db.query(
        "SELECT total_ms, tts_first_ms FROM voice_latency_turns "
        "ORDER BY id DESC LIMIT ?", (max(1, limit),))
    totals = sorted(float(r["total_ms"]) for r in rows)
    firsts = sorted(float(r["tts_first_ms"]) for r in rows)
    under = sum(1 for t in totals if t <= FIRST_AUDIO_TARGET_MS)
    engine_row = db.query_one(
        "SELECT engine FROM voice_latency_turns ORDER BY id DESC LIMIT 1")
    return {
        "count": len(totals),
        "target_ms": FIRST_AUDIO_TARGET_MS,
        "target_met_count": under,
        "p50_total_ms": percentile(totals, 50),
        "p95_total_ms": percentile(totals, 95),
        "p50_tts_first_ms": percentile(firsts, 50),
        "p95_tts_first_ms": percentile(firsts, 95),
        "engine": engine_row["engine"] if engine_row else None,
    }


# --- the live session ----------------------------------------------------------

STATE_IDLE = "idle"
STATE_LISTENING = "listening"
STATE_THINKING = "thinking"
STATE_SPEAKING = "speaking"
STATE_CONFIRMING = "confirming"
STATE_ENDED = "ended"


class LiveVoiceSession:
    """One live conversation.

    The WebSocket handler owns the transport; this object owns the
    state. Mic frames arrive via :meth:`feed_mic` (which returns the
    events the handler must act on); completed utterances start a
    turn via :meth:`start_turn`, which runs in the background and
    posts its events (reply text, audio chunks, errors, latencies)
    to :attr:`events` for the handler to send. Barge-in stops the
    speech turn only — the task behind it is NOT cancelled (V9).

    Callbacks (all optional, all swallowed on error like voice.py):
    ``on_playback_stop`` / ``on_resume`` — the handler stops /
    restarts frontend playback. Barge-in stops the VOICE only
    (V9, Teji 2026-12-18): it never cancels the running task, so
    ``on_stop_run`` is accepted for compatibility and NOT called
    on barge — explicit stop is the only task cancel.
    """

    def __init__(
        self,
        stt: SpeechToText,
        tts: TextToSpeech,
        *,
        settings: dict | None = None,
        conversation_id: str | None = None,
        on_stop_run: Callable[[], None] | None = None,
        on_playback_stop: Callable[[], None] | None = None,
        on_resume: Callable[[], None] | None = None,
    ):
        self.id = "live-" + uuid.uuid4().hex[:12]
        self.stt = stt
        self.tts = tts
        self.settings = dict(settings or {})
        self.conversation_id = conversation_id
        self.state = STATE_IDLE
        self.controller = BargeInController(
            on_stop=self._on_gate_trip,
            on_resume=self._on_resume,
            on_confirmed=self._on_confirmed,
        )
        self.detector = UtteranceDetector()
        self.tracker = LatencyTracker(
            measured_with=f"stt={stt.engine_name} tts={tts.engine_name}")
        self.events: asyncio.Queue[dict] = asyncio.Queue()
        self.turns: list[TurnLatency] = []
        self.active_run_id: str | None = None
        self.playback_rms: float = 0.0
        self.last_transcript: str | None = None
        self.last_reply: str | None = None
        # V9 recap: pichle voice task-loop ka result (route/status/
        # steps), "recap batao" isi se jawab deta hai.
        self.last_task_result: dict | None = None
        self.failures: int = 0
        self._on_stop_run = on_stop_run
        self._on_playback_stop = on_playback_stop
        self._on_resume = on_resume
        self._turn_task: asyncio.Task | None = None
        # V6 gaps choreography: backchannel/filler/endpoint/repair/
        # follow-up/presence/barge-yield timing (voice_choreo.py).
        self.choreo = voice_choreo.VoiceChoreographer()
        self._speech_stopped = False
        self._filler_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._db: Database | None = None
        # V7 speaker gate (optional): bina gate purana behaviour.
        # Asal embedding model Teji GO ke baad aayega; tab handler
        # har utterance par set_speaker_embedding karega.
        self._speaker_gate = None
        self._speaker_embedding = None
        # V4 affect/style hookup: face provider optional hai —
        # bina provider (MediaPipe download Teji GO ke bina nahi)
        # style neutral rehta hai, sirf serious-topic override
        # transcript se lagta hai. Utterance PCM feed_mic se
        # yahan store hota hai (prosody ke liye, disk par nahi).
        self._face_provider = None
        self._last_utterance_pcm: bytes = b""
        self.last_style_decision: dict | None = None
        self.speaker_audit_events: list[dict] = []
        self.last_speaker_decision: dict | None = None

    # -- lifecycle ------------------------------------------------------

    def attach_db(self, db: Database) -> None:
        """Turn latencies are persisted when a DB is attached."""
        self._db = db

    def attach_speaker_gate(
            self, gate: speaker_recognition.SpeakerGate | None) -> None:
        """V7: speaker permission gate lagao. Gate ke audit events
        session list me bhi jate hain aur DB attached ho to audit
        log me bhi (guest haan = NO wahi record hota hai)."""
        self._speaker_gate = gate
        if gate is not None and gate.audit_sink is None:
            gate.audit_sink = self._speaker_audit

    def _speaker_audit(self, event: dict) -> None:
        self.speaker_audit_events.append(event)
        if self._db is not None:
            from . import audit as audit_mod

            audit_mod.log_event(
                self._db, actor="speaker_gate",
                kind=event.get("kind", "speaker"),
                action=event.get("kind", "speaker"),
                detail=event.get("detail", ""), status="blocked")

    def attach_face_provider(self, provider) -> None:
        """V4: camera face-affect provider lagao (interface:
        voice_affect.FaceAffectProvider). None = koi face signal
        nahi, style shift kabhi nahi hoga."""
        self._face_provider = provider

    def note_utterance_audio(self, pcm: bytes) -> None:
        """V4: handler is utterance ka PCM de sakta hai jab
        feed_mic wala rasta na use ho (prosody isi se banta hai;
        audio store/record nahi hota, sirf session memory)."""
        self._last_utterance_pcm = bytes(pcm or b"")

    def set_speaker_embedding(self, embedding) -> None:
        """Is utterance ka embedding (embedder lane dega). Raw
        audio yahan aata hi nahi — sirf vector."""
        self._speaker_embedding = embedding

    def start(self) -> dict:
        self.state = STATE_LISTENING
        return self.status()

    def stop(self) -> dict:
        if self._filler_task is not None and not self._filler_task.done():
            self._filler_task.cancel()
            self._filler_task = None
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()
        self.state = STATE_ENDED
        return self.status()

    def status(self) -> dict:
        return {
            "session_id": self.id,
            "state": self.state,
            "conversation_id": self.conversation_id,
            "engine": {
                "stt": self.stt.engine_name,
                "tts": self.tts.engine_name,
                "available": engines_available(),
            },
            "barge_in": self.controller.status(),
            "turns": len(self.turns),
            "failures": self.failures,
            "choreo": self.choreo.status(),
            "last_transcript": self.last_transcript,
            "last_reply": self.last_reply,
            "style": self.last_style_decision,
        }

    def voice_addendum(self, transcript: str = "") -> str:
        base = voice_system_addendum(
            self.settings.get("reply_language", "en"),
            self.settings.get("voice", ""))
        # V4: prosody + face agree karein tabhi subtle style line
        # judti hai; serious topic par humor/filler OFF override
        # transcript se hi lag jata hai (face ho ya na ho). Koi
        # signal na ho to neutral line — purana behaviour safe.
        face = None
        if self._face_provider is not None:
            try:
                face = self._face_provider.sample()
            except Exception:  # noqa: BLE001 — face fail = neutral
                face = None
        decision = voice_affect.route_style(
            voice_affect.extract_prosody(
                self._last_utterance_pcm, SAMPLE_RATE, transcript),
            face=face, topic_text=transcript)
        self.last_style_decision = {
            "style": decision.style,
            "shift_applied": decision.shift_applied,
            "serious_override": decision.serious_override,
            "reason": decision.reason,
        }
        return base + " " + voice_affect.style_addendum(decision)

    @staticmethod
    def _now_ms() -> float:
        return time.monotonic() * 1000.0

    def _emit_choreo(self, events: list[dict]) -> None:
        for ev in events:
            self.events.put_nowait(ev)

    def presence_pause(self, reason: str = "") -> dict:
        """V6 presence interface: user chala gaya. Mic events ruk
        jaate hain, bolna ruk jaata hai, chal raha kaam nahi rukta.
        Idempotent."""
        events = self.choreo.presence_pause(self._now_ms(), reason)
        if events and self.state == STATE_SPEAKING:
            self._speech_stopped = True
            if self._on_playback_stop is not None:
                with contextlib.suppress(Exception):
                    self._on_playback_stop()
        self._emit_choreo(events)
        return {"paused": self.choreo.presence_paused,
                "state": self.state}

    def presence_resume(self) -> dict:
        """User wapas: wahi state, saaf timing. Idempotent."""
        self._emit_choreo(self.choreo.presence_resume(self._now_ms()))
        return {"paused": self.choreo.presence_paused,
                "state": self.state}

    # -- mic input ------------------------------------------------------

    def feed_mic(self, frame: bytes) -> list[dict]:
        """One mic frame (PCM16 mono 16 kHz, 20 ms). Returns the
        events the handler must act on (possibly none)."""
        if self.choreo.presence_paused:
            return []
        if self.state == STATE_SPEAKING:
            event = self.controller.feed_mic(frame, self.playback_rms)
            if event is not None:
                return [{
                    "type": "stopped",
                    "reason": "barge_in",
                    "state": self.controller.state,
                    "stops": self.controller.stops,
                }]
            return []
        if self.state == STATE_CONFIRMING:
            # Buffered for the stage-2 confirm; the gate stays shut
            # while Dot is silent. The utterance detector also runs
            # here, so the confirm fires when the user stops talking
            # after the trip — not on a fixed timer.
            self.controller.feed_mic(frame, 0.0)
            mark = self.detector.feed(frame)
            if mark == "utterance_end":
                audio = self.detector.take_audio()
                self.note_utterance_audio(audio)
                return [{"type": "confirm_ready", "audio": audio}]
            return []
        if self.state != STATE_LISTENING:
            return []
        # V6 adaptive endpointing: wait baat ki lambai par depend
        # karta hai (partial transcript handler ke paas hota hai,
        # yahan speech_ms hi signal hai).
        self.detector.silence_ms = voice_choreo.endpoint_silence_ms(
            speech_ms=self.detector.speech_ms)
        mark = self.detector.feed(frame)
        now = self._now_ms()
        if mark == "speech_started":
            return (self.choreo.user_speech_started(now)
                    + [{"type": "speech_started"}])
        if mark == "utterance_end":
            audio = self.detector.take_audio()
            self.note_utterance_audio(audio)
            self.choreo.user_utterance_end(now)
            return [{"type": "utterance", "audio": audio}]
        # Backchannel (max-1) mic-frame clock par tick hota hai.
        return self.choreo.tick(now)

    def confirm_audio(self) -> bytes:
        """The mic audio buffered while confirming (for STT)."""
        return bytes(self.controller._confirm_buffer)

    def confirm(self, transcript: str | None = None,
                detector: KeywordDetector | None = None) -> dict:
        """Stage 2: was the stop a real interrupt? A transcript
        decides from its words; a detector decides from the audio.
        Confirmed -> listening (the handler then transcribes the
        buffered audio as the next turn). Rejected -> Dot resumes
        speaking (the handler replays the reply audio)."""
        if self.state != STATE_CONFIRMING:
            return {"confirmed": False, "reason": "not_confirming",
                    "state": self.state}
        use = detector
        if use is None and transcript is not None:
            use = TranscriptDetector(transcript)
        result = self.controller.confirm(use)
        if result.get("confirmed"):
            self.state = STATE_LISTENING
            # V6: barge ne sirf speech roki thi. Kaam sirf tab rukta
            # hai jab transcript mein saaf cancel ho.
            events = self.choreo.user_utterance(
                self._now_ms(), transcript or "")
            self._emit_choreo(events)
            if any(e["kind"] == "action_cancelled" for e in events):
                if (self._turn_task is not None
                        and not self._turn_task.done()):
                    self._turn_task.cancel()
                if self._on_stop_run is not None:
                    with contextlib.suppress(Exception):
                        self._on_stop_run()
        else:
            self.state = STATE_SPEAKING
            self._speech_stopped = False
        return result

    # -- turns ----------------------------------------------------------

    def start_turn(self, transcript: str,
                   run_chat_fn: Callable[..., asyncio.Future],
                   utterance_end_ms: float | None = None) -> bool:
        """Start the think -> speak pipeline in the background.
        False when a turn is already running or the session is not
        listening (the caller keeps the transcript as a plain chat
        message instead — never dropped silently)."""
        if self.state != STATE_LISTENING:
            return False
        if self._turn_task is not None and not self._turn_task.done():
            return False
        self._loop = asyncio.get_running_loop()
        self._turn_task = asyncio.create_task(self._run_turn(
            transcript, run_chat_fn,
            utterance_end_ms if utterance_end_ms is not None
            else time.monotonic() * 1000.0))
        return True

    async def _run_turn(self, transcript: str, run_chat_fn,
                        utterance_end_ms: float) -> None:
        self.state = STATE_THINKING
        self.last_transcript = transcript
        self.events.put_nowait({"type": "state", "state": self.state})
        self.events.put_nowait(
            {"type": "transcript", "text": transcript})
        t_think0 = time.monotonic()
        # V6 repair: garbled par guess nahi, dobara poochho;
        # self-correction par nayi baat hi chalti hai.
        repair_events = self.choreo.user_utterance(
            self._now_ms(), transcript)
        self._emit_choreo(repair_events)
        garbled = [e for e in repair_events
                   if e.get("repair_kind") == "garbled"]
        if garbled:
            self.state = STATE_LISTENING
            self.events.put_nowait({
                "type": "reply_text", "text": garbled[0]["detail"],
                "conversation_id": self.conversation_id})
            self.events.put_nowait(
                {"type": "state", "state": self.state})
            return
        # V6 thinking filler: >3s soch par milestone, dead-air ban.
        self.choreo.thinking_started(self._now_ms())
        self._filler_task = asyncio.create_task(self._filler_ticker())
        # STT ran before this call (in the handler), which stored its
        # timing on the session.
        stt_ms = float(getattr(self, "_last_stt_ms", 0.0) or 0.0)
        # V9 voice task-loop: intent -> route -> milestone (pehla
        # milestone turant, <=2s budget, at_ms sach timing).
        # Time/date/stop/recap fast-path, clarify aur hard-gate
        # agent tak jaata hi nahi (boli haan approval nahi; gate
        # sirf owner HIGH speaker ya typed-PIN-verified flag se
        # khulta hai). Timer/open-app fast intent hai par asal
        # kaam agent ke tools (schedule_task / gui) se hoga —
        # jhootha fast "ho gaya" nahi, isliye wo agent path par
        # jaata hai.
        # V7 speaker gate (main): gate laga ho to role aur
        # confidence wahi se aata hai; mock embedding ka score
        # hard-gate kabhi nahi kholta (fail closed). Gate na ho
        # to settings wala injected confidence (purana behaviour).
        speaker_decision = None
        if self._speaker_gate is not None:
            speaker_decision = self._speaker_gate.authorize(
                self._speaker_embedding,
                scope=str(self.settings.get("speaker_scope")
                          or "general"),
                transcript=transcript,
                pending_gate=self.settings.get("pending_gate"))
            self.last_speaker_decision = speaker_decision
            self.events.put_nowait({
                "type": "voice_milestone", "kind": "speaker",
                "detail": (f"{speaker_decision['mode']}/"
                           f"{speaker_decision['tier']}/"
                           f"{speaker_decision['reason']}")})
        if speaker_decision is not None:
            _conf = (speaker_decision.get("score")
                     if speaker_decision.get("tier") == "HIGH"
                     and not speaker_decision.get("mock") else None)
        else:
            _conf = self.settings.get("speaker_confidence")
        auth = {
            "speaker_confidence": _conf,
            "typed_pin_verified":
                self.settings.get("typed_pin_verified") is True,
        }
        plan = voice_task_loop.plan_voice_command(
            transcript,
            role=(speaker_decision["role"] if speaker_decision
                  else str(self.settings.get("role") or "owner")),
            auth=auth)

        def _milestone(kind, detail):
            self.events.put_nowait({
                "type": "voice_milestone", "kind": kind,
                "detail": detail,
                "at_ms": round(
                    (time.monotonic() - t_think0) * 1000.0, 1)})

        _milestone("intent", plan["intent"])
        _milestone("routed", plan["route"])
        short_circuit = plan["route"] in ("clarify", "hard_gate") \
            or (plan["route"] == "fast_path" and not plan["steps"])
        if speaker_decision is not None \
                and not speaker_decision["allowed"]:
            # Guest personal / hard-gate / guest haan: agent chalta
            # hi nahi, saaf refusal bolta hai.
            short_circuit = True
            if speaker_decision["reason"] == "guest_haan_not_approval":
                reply = ("Guest ki boli hui haan approval nahi hai. "
                         "Approval card par tap karo, tabhi aage "
                         "badhega. Abhi kuch nahi kiya gaya.")
            elif speaker_decision["reason"] == "hard_gate_never_voice":
                reply = ("Ye hard-gate ka kaam hai — voice se "
                         "execute nahi hoga, approval card par tap "
                         "karo. Abhi kuch nahi kiya gaya.")
            else:
                reply = ("Ye personal kaam hai aur awaaz guest mode "
                         "me hai, isliye mana kar raha hoon. "
                         "General sawal pooch sakte ho.")
            result = {"reply": reply, "status": "done",
                      "conversation_id": self.conversation_id}
            _milestone("final", "speaker_refused")
        elif short_circuit:
            out = voice_task_loop.run_voice_command(
                transcript, role=plan["role"], executor=None,
                auth=auth, last_result=self.last_task_result)
            self.last_task_result = out
            result = {"reply": out["reply"], "status": "done",
                      "conversation_id": self.conversation_id}
            _milestone("final", out["status"])
        else:
            _milestone("executing", plan["route"])
            result = None
        try:
            if result is None:
                result = await run_chat_fn(
                    transcript, self.conversation_id,
                    self.voice_addendum(transcript))
        except asyncio.CancelledError:
            # Barge-in cancelled the run: the "stopped" event already
            # went out; just end the task, stay in confirming.
            self.active_run_id = None
            self.choreo.thinking_done(self._now_ms())
            if self._filler_task is not None:
                self._filler_task.cancel()
                self._filler_task = None
            return
        self.active_run_id = None
        self.choreo.thinking_done(self._now_ms())
        if self._filler_task is not None:
            self._filler_task.cancel()
            self._filler_task = None
        if result is not None and not short_circuit:
            _status = (result.get("status")
                       if isinstance(result, dict) else None)
            _reply = (result.get("reply")
                      if isinstance(result, dict) else None)
            _done = bool(_reply) and _status not in (
                "cancelled", "failed")
            self.last_task_result = {
                "intent": plan["intent"], "route": plan["route"],
                "status": "done" if _done else "failed",
                "steps_done": len(plan["steps"]) if _done else 0,
                "steps_total": len(plan["steps"]),
                "reply": _reply or "Agent jawab nahi de paya.",
            }
            _milestone("final", self.last_task_result["status"])
        think_ms = (time.monotonic() - t_think0) * 1000.0
        reply = (result or {}).get("reply") if isinstance(result, dict) else None
        status = (result or {}).get("status") if isinstance(result, dict) else None
        if result and isinstance(result, dict) and result.get("conversation_id"):
            self.conversation_id = result["conversation_id"]
        if not reply or status in ("cancelled", "failed"):
            # Graceful failure (2.12): the turn fails plainly, the
            # reply text is never invented, the session keeps
            # listening, and the failure is counted.
            self.failures += 1
            self.state = STATE_LISTENING
            self.events.put_nowait({
                "type": "error",
                "code": "turn_failed",
                "detail": ("Dot's reply was stopped before it finished."
                           if status == "cancelled" else
                           "Dot could not reach the local model for "
                           "this turn — try again."),
                "state": self.state,
            })
            return
        self.last_reply = reply
        # Spoken replies also appear as TEXT in the thread (spec 15):
        # the event carries the conversation so the composer can
        # append it to the open chat. conversation_id was set above
        # from the run result (or from the WS query param).
        self.events.put_nowait({
            "type": "reply_text", "text": reply,
            "conversation_id": self.conversation_id})
        await self._speak(reply, utterance_end_ms, think_ms, stt_ms)

    async def _filler_ticker(self) -> None:
        """Har 250ms choreo tick: thinking filler >3s par milestone
        event jaata hai, taaki khamoshi kabhi 3s cross na kare."""
        try:
            while True:
                await asyncio.sleep(0.25)
                self._emit_choreo(self.choreo.tick(self._now_ms()))
        except asyncio.CancelledError:
            return

    async def _speak(self, reply: str, utterance_end_ms: float,
                     think_ms: float, stt_ms: float,
                     record_latency: bool = True) -> None:
        """Speak one reply: TTS in a worker thread, chunks forwarded
        as they arrive. Shared by turns and by the false-stop replay
        (which re-speaks the last reply from the start and records no
        new latency — it is a resume, not a new turn)."""
        speakable = speakable_text(reply)
        # TTS streams in a worker thread (it blocks on the engine);
        # chunks are forwarded to the event queue as they arrive, so
        # first-audio latency is the first chunk, not the whole reply.
        self.state = STATE_SPEAKING
        self._speech_stopped = False
        self.choreo.dot_speaking_started(
            self._now_ms(),
            action_running=self._turn_task is not None
            and not self._turn_task.done())
        # V6 human rhythm: jumlon ke beech 300-800ms saans ka plan
        # frontend/TTS ko jaata hai (colours/UI untouched).
        self.events.put_nowait({
            "type": "voice_rhythm",
            "plan": voice_choreo.rhythm_plan(speakable)})
        self.controller.start_speaking()
        self.events.put_nowait({"type": "state", "state": self.state})
        t_tts0 = time.monotonic()
        self._last_first_ms: float | None = None
        self._last_first_total_ms: float | None = None
        try:
            await asyncio.to_thread(
                self._collect_tts, speakable, t_tts0, utterance_end_ms,
                think_ms, stt_ms)
        except asyncio.CancelledError:
            # Barge-in mid-speech: stop here, stay confirming.
            return
        except EngineUnavailable as e:
            self.failures += 1
            self.state = STATE_LISTENING
            self.events.put_nowait({
                "type": "error",
                "code": "tts_unavailable",
                "detail": str(e),
                "reply_text": reply,
                "state": self.state,
            })
            return
        if self._last_first_ms is None:
            # TTS produced no audio at all: say so plainly, keep the
            # reply text (it is already saved in chat history).
            self.failures += 1
            self.state = STATE_LISTENING
            self.events.put_nowait({
                "type": "error",
                "code": "tts_empty",
                "detail": "Speech synthesis produced no audio for "
                          "this reply — the text is in Chat.",
                "reply_text": reply,
                "state": self.state,
            })
            return
        if record_latency:
            self._finish_speaking(utterance_end_ms, think_ms, stt_ms,
                                  self._last_first_ms)
        else:
            self.controller.finish_speaking()
            self.state = STATE_LISTENING
            self.events.put_nowait({"type": "state", "state": self.state})

    def start_replay(self) -> bool:
        """Re-speak the last reply from the start (after a false
        stop: stage 2 found no interrupt word). Only valid while
        speaking after a resume, with a reply to replay."""
        if self.state != STATE_SPEAKING or not self.last_reply:
            return False
        if self._turn_task is not None and not self._turn_task.done():
            return False
        self._turn_task = asyncio.create_task(self._speak(
            self.last_reply, time.monotonic() * 1000.0, 0.0, 0.0,
            record_latency=False))
        return True

    def _collect_tts(self, speakable: str, t_tts0: float,
                     utterance_end_ms: float, think_ms: float,
                     stt_ms: float) -> None:
        """Worker-thread TTS pull: forwards each chunk to the event
        queue thread-safely and records first-chunk timing."""
        loop = self._loop
        first_at: float | None = None
        try:
            chunks = self.tts.synthesize(
                speakable, self.settings.get("voice", ""),
                self.settings.get("reply_language", "en"))
            for chunk in chunks:
                if not chunk or self._speech_stopped:
                    # Barge/presence: speech ruki hai, chunk phenko —
                    # kaam (turn task) apni jagah chalta rehta hai.
                    continue
                now = time.monotonic()
                if first_at is None:
                    first_at = now
                    self._last_first_ms = (now - t_tts0) * 1000.0
                    self._last_first_total_ms = (
                        now * 1000.0 - utterance_end_ms)
                self.playback_rms = pcm16_rms(chunk)
                if loop is not None:
                    loop.call_soon_threadsafe(
                        self.events.put_nowait,
                        {"type": "audio",
                         "data_b64": base64.b64encode(chunk).decode("ascii"),
                         "sample_rate": SAMPLE_RATE})
        except EngineUnavailable:
            raise
        except Exception as e:
            # surface as an honest error event, never as silence.
            if loop is not None:
                loop.call_soon_threadsafe(
                    self.events.put_nowait,
                    {"type": "error", "code": "tts_failed",
                     "detail": f"Speech synthesis failed: {e}"})
            raise EngineUnavailable(str(e)) from e

    def _finish_speaking(self, utterance_end_ms: float, think_ms: float,
                         stt_ms: float, first_ms: float | None) -> None:
        if self.state != STATE_SPEAKING:
            return  # barged-in while finishing: confirming owns it
        self.controller.finish_speaking()
        self.state = STATE_LISTENING
        total_ms = getattr(self, "_last_first_total_ms", None)
        turn = TurnLatency(
            turn_id="turn-" + uuid.uuid4().hex[:8],
            started_at=now_iso(),
            stt_ms=stt_ms,
            think_ms=think_ms,
            tts_first_ms=first_ms if first_ms is not None else 0.0,
            total_ms=total_ms if total_ms is not None else think_ms,
            engine=f"stt={self.stt.engine_name} "
                   f"tts={self.tts.engine_name}",
        )
        self.turns.append(turn)
        self.tracker.record(turn)
        if self._db is not None:
            # A failed latency write must never break the conversation.
            with contextlib.suppress(sqlite3.Error):
                record_turn_latency(self._db, turn)
        self.events.put_nowait({"type": "state", "state": self.state})
        self.choreo.action_done(self._now_ms())
        # V6 follow-up ~5s window + sawaal par turn-yield.
        self._emit_choreo(self.choreo.dot_finished_speaking(
            self._now_ms(),
            asked_question=(self.last_reply or "").strip()
            .endswith("?")))
        self.events.put_nowait({"type": "turn_latency",
                                "latency": turn.as_dict()})

    # -- barge-in callbacks ---------------------------------------------

    def _on_gate_trip(self) -> None:
        """Stage 1 tripped. V6+V9 rule: speech-stop != action-cancel
        — sirf bolna/playback rukta hai, floor user ko milta hai,
        chal raha kaam CHALTA rehta hai (``on_stop_run`` yahan call
        nahi hota). Kaam sirf stage-2 confirm par saaf
        "band karo/cancel" sunne par rukta hai (confirm())."""
        self.state = STATE_CONFIRMING
        self.detector.reset()
        self._speech_stopped = True
        self._emit_choreo(self.choreo.barge_in(self._now_ms()))
        if self._on_playback_stop is not None:
            with contextlib.suppress(Exception):
                self._on_playback_stop()

    def _on_resume(self) -> None:
        if self._on_resume is not None:
            # Arbitrary caller-supplied callback; see _on_gate_trip.
            with contextlib.suppress(Exception):
                self._on_resume()

    def _on_confirmed(self) -> None:
        self.state = STATE_LISTENING
        self.detector.reset()


class LiveVoiceHub:
    """All live sessions on this server (one per open conversation).
    Sessions are in-memory only: a restart ends them, and the chat
    history (the durable record) is untouched."""

    def __init__(self):
        self._sessions: dict[str, LiveVoiceSession] = {}
        self._lock = threading.Lock()

    def create(self, session: LiveVoiceSession) -> LiveVoiceSession:
        with self._lock:
            self._sessions[session.id] = session
        return session

    def get(self, session_id: str) -> LiveVoiceSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def remove(self, session_id: str) -> LiveVoiceSession | None:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is not None:
            session.stop()
        return session

    def active(self) -> list[dict]:
        with self._lock:
            return [s.status() for s in self._sessions.values()
                    if s.state != STATE_ENDED]

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)
