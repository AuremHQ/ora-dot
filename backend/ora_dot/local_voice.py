"""Local voice engines for Dot (lane E, v2 items 2.1 / 2.2 / 2.7 / 2.12 /
2.13 / 2.14 / 9.3).

Everything in this module runs ON the PC. No audio ever leaves it:
there is no network call anywhere in the audio path — the module
imports stdlib only at import time, and the engines it shells out to
or imports lazily (faster-whisper, whisper.cpp, Piper) all run local
models. ``test_local_voice.py::test_no_network_in_audio_path`` proves
it by grepping this file for network imports.

Engine picks — from the Nov 23 live-voice spike
(``ora-dot-live-voice-spike-report.md``), measured on Teji's PC,
not guessed:

- STT: faster-whisper ``small`` first, **compute_type int8** (Part E
  G41 — int8 specified, on CPU and CUDA alike). The spike bench:
  whisper small got 9/11 clips' content right vs Nemotron 3.5's
  8/11, and whisper always outputs Roman script + digits (Nemotron
  outputs Devanagari even for English speech and numbers as words,
  and its streaming mode drops one-word utterances entirely).
  whisper.cpp is the fallback (same ``small`` model,
  ``ggml-small.bin`` already on the PC). GPU: faster-whisper uses
  CUDA when ctranslate2 sees it (RTX 5060 on the PC); CPU otherwise.
  Int8-vs-float16 accuracy on this workload is UNMEASURED (the spike
  benched whisper.cpp, not faster-whisper compute types) — if int8
  ever mishears, the compute type is one line to change.
- TTS: Piper first. The spike's three TTS engines ALL failed on the
  PC (Magpie v2607 rejected by nemo-speech, Voxi deps missing,
  Kokoro's bit-perfect model crashes onnxruntime 1.24.4 natively) —
  so Piper, a small onnx VITS voice that needs no onnxruntime
  repair, is the engine that can actually ship. Voices verified to
  exist: ``en_US-lessac-medium`` (English) and
  ``hi_IN-pratham-medium`` / ``priyamvada`` / ``rohan`` (Hindi).
  Kokoro stays listed as BLOCKED until Teji approves the
  onnxruntime repair (spike decision #2).
- Hinglish (2.14): whisper auto-detect for STT (the spike showed
  whisper outputs Roman always — the Hinglish script), and the
  Hindi Piper voice for TTS (Roman Hindi spoken with a hi-IN
  voice, same mapping the browser path already uses).
  Punjabi: STT maps pa-IN -> whisper ``pa``; TTS has NO Piper
  Punjabi voice, so pa-IN speak honestly reports unavailable
  instead of silently speaking English.

Echo-cancel (2.13) — the spike's measured verdict:
``spike_selfconv_161440.json`` (re-read on the VM, Nov 26) shows
Dot's own speech triggering **8 / 37 / 28 false turns per 5 min**
(NLMS AEC, gains 0.3 / 0.6 / 1.0) and **8 false turns in 1 min**
on the raw mic. The v2 list's "8-37 false turns" is REAL — it is
the min-max across those three NLMS gain settings. The parent's
"0 false alarms in 60 s" is a DIFFERENT measurement (the 20 s
Dot-only AEC probe, ``spike_aec_141247.json``: 0/468 raw-mic VAD
windows) — short bursts are gated by the mic array, continuous
Dot speech is not. And NLMS AEC itself FAILED live (-4 to -10 dB:
it makes the echo louder). So this module does NOT ship another
software AEC. :class:`EchoGuard` instead gates the mic by playback
state: while Dot is speaking, mic frames never reach STT at all —
they go only to the existing energy gate (:mod:`ora_dot.voice`)
for barge-in. False turns while speaking are 0 by construction;
:func:`measure_echo_false_turns` measures exactly that on 5 min
of synthetic Dot-only audio at the calibrated echo gain. The
live-room re-measurement is a PC test-plan item, not a VM claim.

- **Silero VAD (Part E G40):** :mod:`ora_dot.silero_vad` — the same
  stack the Nov 23 spike used (sherpa-onnx ``VadModel``,
  ``silero_vad.onnx``, threshold 0.5, 512-sample windows), with a
  direct-onnxruntime fallback and an energy fallback that is
  honestly labelled, never called Silero. VAD is the second layer
  next to the echo guard: the guard keeps Dot's own voice out of
  STT, VAD keeps non-speech out (PTT endpointing + a transcribe
  pre-check that refuses audio with no speech in it). The spike's
  false-turn counts ARE VAD segments on this detector — see the
  REPORT.md forensic note for what that does and does not prove.

Push-to-talk engine side (2.7): :class:`PushToTalkSession` holds
mic frames and ends the utterance on bounded silence (2.5 s —
the spike ruled Smart Turn out and settled on VAD + bounded
silence 2.5-3 s), on release, or at a 120 s cap. The hotkey that
starts/stops it is lane D's wiring; this is the mic path. Voice
RECORDING (capture/store/replay) is a different lane's work and
is deliberately NOT here — PTT audio goes straight to STT and is
never stored.

Graceful failure (2.12): every engine failure raises
:class:`VoiceError` with a plain reason, an install/fix hint, and
whether a retry can help — and a partial transcript when STT got
that far. Nothing ever reports success it did not perform.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import silero_vad, stt_quality, tts_expression
from .voice import BargeInController, pcm16_rms
from .voice_settings import REPLY_LANGUAGES

__all__ = [
    "ASR_TO_WHISPER",
    "EchoGuard",
    "EngineRegistry",
    "FasterWhisperEngine",
    "KokoroEngine",
    "LiveSttAdapter",
    "LiveTtsAdapter",
    "LocalMicSource",
    "MicSource",
    "PiperEngine",
    "PushToTalkSession",
    "SttEngine",
    "TtsEngine",
    "UnavailableEngine",
    "VoiceError",
    "VoiceFailure",
    "available_voices",
    "detect_engines",
    "get_registry",
    "measure_echo_false_turns",
    "pcm16_to_wav",
    "resolve_bot_voice",
    "resolve_stt_language",
    "resolve_tts_voice",
    "split_pcm_segments",
    "stt_bias_prompt",
    "wav_to_pcm16",
    "wire_live_engines",
]

SAMPLE_RATE = 16000
# Spike bench winner (9/11 content) — whisper.cpp small, ggml-small.bin
# 487,601,967 B on the PC.
STT_MODEL = "small"
# Spike: VAD detection alone is ~1.9 s; endpointing is VAD + bounded
# silence 2.5-3 s (Smart Turn ruled out: P(complete) 0.71-0.73 on
# everything, it does not discriminate).
PTT_SILENCE_END_S = 2.5
PTT_MIN_SPEECH_S = 0.3
PTT_MAX_S = 120.0
# EchoGuard: mic stays gated this long after playback ends (tail).
ECHO_TAIL_S = 0.3
# Calibrated on the PC (voice.py, Phase B echo calibration): the mic
# hears Dot's own speech ~28 dB below the playback reference level.
ECHO_GAIN = 0.0388

# BCP-47 (voice_settings) -> whisper language code. Hinglish is NOT
# in this table on purpose: it resolves to auto-detect (None).
ASR_TO_WHISPER = {
    "en-US": "en",
    "en-IN": "en",
    "hi-IN": "hi",
    "pa-IN": "pa",
}

# Reply language -> Piper voice id (rhasspy/piper-voices on HF).
# G7 Jarvis: Teji selected male Piper Rohan (hi_IN-rohan-medium,
# calm-serious variant) 2026-12-16 as the Hindi/Hinglish default.
# There is NO Piper Punjabi
# voice, so pa-IN is absent here on purpose — speak() must say so.
REPLY_TO_PIPER_VOICE = {
    "en": "en_US-lessac-medium",
    "hi": "hi_IN-rohan-medium",
    "hinglish": "hi_IN-rohan-medium",
}

# Spike self-conversation baseline (spike_selfconv_161440.json, Nov 23):
# false turns per 5 min of Dot speaking, NLMS AEC at three gains.
SPIKE_FALSE_TURNS_PER_5MIN = {"gain_0.3": 8, "gain_0.6": 37, "gain_1.0": 28}
SPIKE_FALSE_TURNS_RAW_1MIN = 8


@dataclass
class VoiceError(Exception):
    """A voice step failed — with the reason, the fix, and whether a
    retry can help. Never a bare exception: the API turns this into
    ``{"ok": False, "error": ..., "hint": ..., "retryable": ...}`` so
    the pane can show the transcript/retry instead of pretending."""

    reason: str
    hint: str = ""
    retryable: bool = False
    partial_transcript: str = ""

    def __str__(self) -> str:
        return self.reason

    def as_dict(self) -> dict:
        return {
            "ok": False,
            "error": self.reason,
            "hint": self.hint,
            "retryable": self.retryable,
            "partial_transcript": self.partial_transcript,
        }


@dataclass
class VoiceFailure:
    """Graceful-failure result (2.12): what the user still has when a
    voice step fails — the text to read, the transcript so far, and
    the retry."""

    what_failed: str
    error: str
    hint: str
    retryable: bool
    text_to_read: str = ""
    partial_transcript: str = ""

    def as_dict(self) -> dict:
        return {
            "ok": False,
            "what_failed": self.what_failed,
            "error": self.error,
            "hint": self.hint,
            "retryable": self.retryable,
            "text_to_read": self.text_to_read,
            "partial_transcript": self.partial_transcript,
        }


# --- WAV / PCM helpers (stdlib only) -------------------------------------


def pcm16_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap raw PCM16 mono bytes in a WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _resample_pcm16_mono(pcm: bytes, src_rate: int,
                         dst_rate: int = SAMPLE_RATE) -> bytes:
    """Linear-interpolation resample of PCM16 mono, stdlib only.

    Piper medium voices (Rohan included) speak at 22050 Hz while
    the live protocol is 16000 Hz; without this the TTS adapter
    refused every real reply. Linear interpolation is enough for
    speech playback and keeps duration exact: N src samples become
    round(N * dst / src) dst samples."""
    if src_rate == dst_rate or not pcm:
        return pcm
    src = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    count = round(len(src) * dst_rate / src_rate)
    out = []
    for i in range(count):
        pos = i * src_rate / dst_rate
        lo = int(pos)
        hi = min(lo + 1, len(src) - 1)
        frac = pos - lo
        out.append(round(src[lo] * (1 - frac) + src[hi] * frac))
    return struct.pack(f"<{count}h", *out)


def wav_to_pcm16(data: bytes, *, resample: bool = False) -> bytes:
    """Decode a 16-bit PCM WAV to raw PCM16 mono at 16 kHz.

    Only 16-bit PCM WAV is accepted. Anything else (webm/opus from
    MediaRecorder, MP3) is refused with a plain reason — the pane
    captures raw PCM16, so a WAV here means a real bug, not a
    format to silently transcode. A wrong sample rate is refused
    too, UNLESS ``resample=True``: that is only for Piper TTS
    output (22050 Hz medium voices), which is resampled locally
    to 16000 Hz for the live protocol.
    """
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getcomptype() != "NONE":
                raise VoiceError(
                    "audio must be 16-bit PCM WAV",
                    hint="The Voice pane sends raw PCM16; re-record "
                         "from the pane.",
                    retryable=True)
            rate = w.getframerate()
            if rate != SAMPLE_RATE and not resample:
                raise VoiceError(
                    f"audio must be {SAMPLE_RATE} Hz, got "
                    f"{rate} Hz",
                    hint="The Voice pane records at 16 kHz; re-record "
                         "from the pane.",
                    retryable=True)
            frames = w.readframes(w.getnframes())
            if w.getnchannels() == 2:
                # Downmix stereo to mono, sample by sample.
                samples = struct.unpack(f"<{len(frames) // 2}h", frames)
                frames = struct.pack(f"<{len(samples) // 2}h",
                                     *samples[0::2])
            if rate != SAMPLE_RATE:
                return _resample_pcm16_mono(frames, rate)
            return frames
    except VoiceError:
        raise
    except Exception as exc:  # not a WAV at all
        raise VoiceError(
            "audio is not a readable WAV file",
            hint="The Voice pane sends raw PCM16 or WAV; re-record "
                 "from the pane.",
            retryable=True) from exc


# --- STT 1.3b: language auto-detect (Teji 2026-12-18 15:41) ----------
# Pinned language is BANNED. Any user, any area: language is picked
# per utterance (segment-wise for code-switching), never from config.
# The old default (asr=en-IN + reply=en) pinned English while Teji
# speaks Hinglish — the main wrong-words cause (STT audit 15:34).
STT_DETECT_CONFIDENT = 0.60   # pass-1 prob at/above: one transcribe
STT_REPAIR_LOGPROB = -1.0     # avg segment logprob below: repair
STT_REPAIR_DETECT = 0.35      # detect prob below + weak STT: repair
STT_REPAIR_PROMPT = stt_quality.REPAIR_PROMPT
# Region vocabulary bias: names/local words STT gets up front, per
# detected language, so they are not guessed from sound alone.
REGION_VOCAB = ("Tejinder", "Teji", "Gurnaman", "Brampton", "Aurem",
                "ORA", "Dot", "Ora Dot")
_REGION_WORDS = {
    "hi": ("karo", "batao", "bhejo", "kholo", "band", "chalu",
           "kaam", "kal", "aaj", "theek hai", "ruko"),
    "pa": ("karo", "dasso", "bhejo", "kholo", "band", "kam",
           "kal", "ajj", "theek hai", "ruko"),
    "en": ("open", "close", "report", "meeting", "timer",
           "reminder", "message"),
}


def stt_bias_prompt(language: str | None,
                    extra_vocab=()) -> str:
    """initial_prompt bias for one detected language (V3:
    names + projects + Hinglish words, caller extra vocab)."""
    return stt_quality.build_bias(language, extra_vocab)["prompt"]


def split_pcm_segments(pcm: bytes, sample_rate: int = SAMPLE_RATE,
                       silence_s: float = 0.4,
                       min_speech_s: float = 0.3):
    """Split PCM16 mono on silence gaps -> [(start_s, end_s, bytes)].

    Code-switching is segment-wise: each speech segment gets its own
    language detect + transcribe, so Hindi then English in one
    utterance is not forced into one language. No gap -> one segment.
    """
    usable = pcm[:len(pcm) - (len(pcm) % 2)]
    if not usable:
        return []
    frame = int(sample_rate * 0.02)          # 20 ms frames
    samples = struct.unpack(f"<{len(usable) // 2}h", usable)
    loud = []
    for i in range(0, len(samples), frame):
        chunk = samples[i:i + frame]
        rms = (sum(v * v for v in chunk) / max(len(chunk), 1)) ** 0.5
        loud.append(rms > 160)               # ~ -46 dBFS floor
    gap_frames = max(1, int(silence_s / 0.02))
    spans, start, gap = [], None, 0
    for idx, is_loud in enumerate(loud):
        if is_loud:
            if start is None:
                start = idx
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= gap_frames:
                spans.append((start, idx - gap + 1))
                start, gap = None, 0
    if start is not None:
        spans.append((start, len(loud)))
    out = []
    for a, b in spans:
        if (b - a) * 0.02 < min_speech_s:
            continue
        lo, hi = a * frame * 2, min(b * frame * 2, len(usable))
        out.append((a * 0.02, b * 0.02, usable[lo:hi]))
    return out or [(0.0, len(usable) / 2 / sample_rate, usable)]


def resolve_stt_language(asr_language: str,
                         reply_language: str) -> str | None:
    """STT language for a turn: always None (auto-detect, 1.3b).

    Config values are accepted for call-site compatibility and
    deliberately ignored for STT — pinning is banned. Reply/TTS
    language is a separate setting and is untouched.
    """
    return None


def resolve_tts_voice(reply_language: str) -> str:
    """Piper voice id for a reply language.

    Punjabi has no Piper voice: that is reported, never silently
    replaced with English.
    """
    if reply_language not in REPLY_LANGUAGES:
        raise VoiceError(
            f"reply_language must be one of {list(REPLY_LANGUAGES)}, "
            f"got '{reply_language}'",
            hint="Pick the reply language in the Voice pane.",
            retryable=False)
    voice = REPLY_TO_PIPER_VOICE.get(reply_language)
    if voice is None:
        raise VoiceError(
            "No local Piper voice exists for Punjabi yet",
            hint="Piper ships no pa-IN voice. Use Hindi or English "
                 "for read-aloud, or wait for a Punjabi voice to be "
                 "added.",
            retryable=False)
    return voice


def resolve_bot_voice(bot_voice: str | None,
                      reply_language: str) -> str:
    """The Piper voice a bot speaks with (Phase 6): the bot's own
    voice when it picked one, else today's reply-language default.
    The bot voice was format-validated at save time (bots.py); a
    voice that is not downloaded fails honestly in PiperEngine,
    never a cloud fallback."""
    voice = (bot_voice or "").strip()
    if voice:
        return voice
    return resolve_tts_voice(reply_language)


def available_voices(data_dir: str | Path) -> list[str]:
    """Downloaded Piper voices on this PC: ``<id>.onnx`` +
    ``<id>.onnx.json`` pairs in ``<data_dir>/voices``. A half
    download (model without config) is not offered."""
    voices_dir = Path(data_dir) / "voices"
    if not voices_dir.is_dir():
        return []
    out = []
    for model in sorted(voices_dir.glob("*.onnx")):
        if (voices_dir / f"{model.name}.json").exists():
            out.append(model.name[: -len(".onnx")])
    return out


# --- engine protocols -----------------------------------------------------


class SttEngine(Protocol):
    """Local speech-to-text. ``language`` is a whisper code or None
    (auto-detect). Returns ``{"text": ..., "language": ...}``."""

    def transcribe(self, pcm: bytes, language: str | None) -> dict: ...

    @property
    def describe(self) -> dict: ...


class TtsEngine(Protocol):
    """Local text-to-speech. Returns WAV bytes."""

    def synthesize(self, text: str, voice_id: str) -> bytes: ...

    @property
    def describe(self) -> dict: ...


class UnavailableEngine:
    """Placeholder engine: installed nowhere. Every call fails with
    the reason + the install hint, never with a crash or a fake
    result. Both protocols in one class so the registry stays
    simple."""

    def __init__(self, kind: str, reason: str, hint: str) -> None:
        self.kind = kind
        self.reason = reason
        self.hint = hint

    @property
    def describe(self) -> dict:
        return {"engine": "none", "installed": False,
                "reason": self.reason, "hint": self.hint,
                "local_only": True}

    def transcribe(self, pcm: bytes, language: str | None) -> dict:
        raise VoiceError(self.reason, hint=self.hint, retryable=False)

    def synthesize(self, text: str, voice_id: str) -> bytes:
        raise VoiceError(self.reason, hint=self.hint, retryable=False)


class FasterWhisperEngine:
    """STT via faster-whisper (primary). Lazy import + lazy model
    load: importing this module never pulls the model in, and the
    ~488 MB ``small`` model loads once per registry lifetime."""

    def __init__(self, model: str = STT_MODEL,
                 device: str | None = None,
                 compute_type: str | None = None,
                 extra_vocab=()) -> None:
        self.model_name = model
        # V3: caller-known names/projects biased into every
        # segment (on top of the built-in name/project/Hinglish
        # vocab in stt_quality.build_bias).
        self.extra_vocab = tuple(extra_vocab or ())
        self.device = device or _best_device()
        # Part E G41: int8 specified, on CPU and CUDA alike.
        # faster-whisper/ctranslate2 supports int8 on CUDA; it halves
        # VRAM vs float16. Int8-vs-float16 accuracy on this workload
        # is UNMEASURED (the spike benched whisper.cpp, not
        # faster-whisper compute types) — if int8 ever mishears, this
        # is the one line to change.
        self.compute_type = compute_type or "int8"
        self._model = None

    @property
    def describe(self) -> dict:
        return {"engine": "faster-whisper", "installed": True,
                "model": self.model_name, "device": self.device,
                "compute_type": self.compute_type, "local_only": True}

    def _make_model(self, device: str):
        from faster_whisper import WhisperModel
        return WhisperModel(
            self.model_name, device=device,
            compute_type=self.compute_type)

    def _load(self):
        if self._model is None:
            self._model = self._make_model(self.device)
        return self._model

    def transcribe(self, pcm: bytes, language: str | None) -> dict:
        """Two-pass auto-detect STT (1.3b). ``language`` is ignored:
        pinned language is banned, every segment auto-picks.

        Pass 1 detect_language per speech segment; pass 2 transcribe
        in that language with region vocab bias. Low detect
        confidence tries the top-2 languages and keeps the better
        STT confidence; both weak -> repair_needed, empty text,
        never a guess.
        """
        if not pcm:
            raise VoiceError("No audio to transcribe",
                             hint="Hold the button while you speak, "
                                  "then release.",
                             retryable=True)
        model = self._load()
        try:
            return self._transcribe_auto(model, pcm)
        except VoiceError:
            raise
        except Exception as exc:
            # GPU visible but CUDA libraries missing (Teji's PC
            # 2026-12-17): fall back once to CPU, stay there.
            msg = str(exc).lower()
            cuda_dead = self.device != "cpu" and any(
                k in msg for k in ("cublas", "cudnn", "cuda", ".dll"))
            if not cuda_dead:
                raise VoiceError(
                    f"Local STT failed: {exc}",
                    hint="The faster-whisper model failed on this "
                         "audio. Retry once; if it keeps failing, "
                         "restart Dot.",
                    retryable=True) from exc
            self.device = "cpu"
            self._model = self._make_model("cpu")
            try:
                return self._transcribe_auto(self._model, pcm)
            except Exception as exc2:
                raise VoiceError(
                    f"Local STT failed: {exc2}",
                    hint="The faster-whisper model failed on this "
                         "audio. Retry once; if it keeps failing, "
                         "restart Dot.",
                    retryable=True) from exc2

    @staticmethod
    def _audio_array(pcm: bytes):
        usable = pcm[:len(pcm) - (len(pcm) % 2)]
        try:
            import numpy as np
            return (np.frombuffer(usable, dtype=np.int16)
                    .astype(np.float32) / 32768.0)
        except ImportError:  # tests / no numpy: plain float list
            return [v / 32768.0 for v in
                    struct.unpack(f"<{len(usable) // 2}h", usable)]

    def _transcribe_one(self, model, audio, lang):
        bias = stt_quality.build_bias(lang, self.extra_vocab)
        try:
            segments, _info = model.transcribe(
                audio, language=lang,
                initial_prompt=bias["prompt"],
                hotwords=bias["hotwords"],
                condition_on_previous_text=False)
        except TypeError:
            # Older faster-whisper without hotwords: prompt bias
            # alone, never a crash for a bias parameter.
            segments, _info = model.transcribe(
                audio, language=lang,
                initial_prompt=bias["prompt"],
                condition_on_previous_text=False)
        segs = list(segments)
        text = "".join(s.text for s in segs).strip()
        logprob = (sum(s.avg_logprob for s in segs) / len(segs)
                   if segs else -9.0)
        no_speech = [getattr(s, "no_speech_prob", None)
                     for s in segs]
        no_speech = [v for v in no_speech if v is not None]
        compression = [getattr(s, "compression_ratio", None)
                       for s in segs]
        compression = [v for v in compression if v is not None]
        return {"text": text, "avg_logprob": logprob,
                "no_speech_prob": (sum(no_speech) / len(no_speech)
                                   if no_speech else None),
                "compression_ratio": (max(compression)
                                      if compression else None)}

    def _transcribe_auto(self, model, pcm: bytes) -> dict:
        # V3 weak voice: lift weak-but-real speech before segment
        # split + STT; silence and loud audio pass through as-is.
        pcm, weak_info = stt_quality.normalize_weak_pcm(pcm)
        parts, languages, seg_rows = [], [], []
        repair, repair_reason = False, ""
        confidences = []
        for start_s, end_s, chunk in split_pcm_segments(pcm):
            audio = self._audio_array(chunk)
            if hasattr(model, "detect_language"):
                lang, prob, ranked = model.detect_language(audio)
                ranked = sorted(ranked or [(lang, prob)],
                                key=lambda kv: -kv[1])
            else:  # older faster-whisper: detect via transcribe info
                bias = stt_quality.build_bias(None, self.extra_vocab)
                segs, info = model.transcribe(
                    audio, language=None,
                    initial_prompt=bias["prompt"],
                    condition_on_previous_text=False)
                segs = list(segs)
                row = {"text": "".join(s.text for s in segs).strip(),
                       "avg_logprob": (
                           sum(s.avg_logprob for s in segs)
                           / len(segs) if segs else -9.0),
                       "no_speech_prob": None,
                       "compression_ratio": None}
                chosen = info.language
                chosen_prob = getattr(info, "language_probability",
                                      None)
                verdict = stt_quality.confidence_verdict(
                    chosen_prob, row["avg_logprob"],
                    text=row["text"])
                if verdict["repair_needed"]:
                    repair = True
                    repair_reason = verdict["reason"]
                    continue
                parts.append(row["text"])
                languages.append(chosen)
                confidences.append((chosen_prob, row["avg_logprob"]))
                seg_rows.append({"text": row["text"],
                                 "language": chosen,
                                 "start": start_s, "end": end_s,
                                 "confidence": chosen_prob,
                                 "avg_logprob": row["avg_logprob"]})
                continue
            if prob >= STT_DETECT_CONFIDENT or len(ranked) < 2:
                row = self._transcribe_one(model, audio, lang)
                chosen, chosen_prob = lang, prob
            else:
                # Low detect confidence: top-2, STT confidence wins.
                tries = []
                for cand, cand_prob in ranked[:2]:
                    r = self._transcribe_one(model, audio, cand)
                    tries.append((r["avg_logprob"], cand,
                                  cand_prob, r))
                tries.sort(key=lambda t: -t[0])
                _lp, chosen, chosen_prob, row = tries[0]
            # V3 confidence repair: a low-confidence guess is
            # banned whatever the detector said — drop the segment
            # and ask again instead of feeding a guess onward.
            verdict = stt_quality.confidence_verdict(
                chosen_prob, row["avg_logprob"],
                no_speech_prob=row["no_speech_prob"],
                compression_ratio=row["compression_ratio"],
                text=row["text"])
            if verdict["repair_needed"]:
                repair = True
                repair_reason = verdict["reason"]
                continue
            parts.append(row["text"])
            languages.append(chosen)
            confidences.append((chosen_prob, row["avg_logprob"]))
            seg_rows.append({"text": row["text"],
                             "language": chosen,
                             "start": start_s, "end": end_s,
                             "confidence": chosen_prob,
                             "avg_logprob": row["avg_logprob"],
                             "no_speech_prob": row["no_speech_prob"],
                             "compression_ratio":
                                 row["compression_ratio"]})
        confidence = {
            "detect_prob": (min(c[0] for c in confidences
                                if c[0] is not None)
                            if any(c[0] is not None
                                   for c in confidences) else None),
            "avg_logprob": (sum(c[1] for c in confidences)
                            / len(confidences)
                            if confidences else None),
        }
        if repair and not parts:
            return {"text": "", "language": None, "languages": [],
                    "segments": seg_rows, "repair_needed": True,
                    "repair_reason": repair_reason,
                    "repair_prompt": STT_REPAIR_PROMPT,
                    "confidence": confidence,
                    "weak_voice": weak_info}
        dominant = (max(set(languages), key=languages.count)
                    if languages else None)
        return {"text": " ".join(p for p in parts if p).strip(),
                "language": dominant, "languages": languages,
                "segments": seg_rows, "repair_needed": repair,
                "repair_reason": repair_reason,
                "repair_prompt": STT_REPAIR_PROMPT if repair else "",
                "confidence": confidence, "weak_voice": weak_info}

class WhisperCppEngine:
    """STT via a whisper.cpp binary (fallback). Shells to the local
    binary with the ``small`` model already on the PC — no server,
    no network. The binary path is configurable; the default probes
    PATH for ``whisper-cli``."""

    def __init__(self, binary: str | None = None,
                 model_path: str | None = None) -> None:
        self.binary = binary or shutil.which("whisper-cli") or ""
        self.model_path = model_path or ""

    @property
    def describe(self) -> dict:
        return {"engine": "whisper.cpp", "installed": bool(self.binary),
                "model": STT_MODEL, "binary": self.binary or None,
                "local_only": True}

    def transcribe(self, pcm: bytes, language: str | None) -> dict:
        if not self.binary:
            raise VoiceError(
                "whisper.cpp is not installed",
                hint="Install faster-whisper instead "
                     "(pip install faster-whisper) — it is the primary "
                     "STT engine.",
                retryable=False)
        if not pcm:
            raise VoiceError("No audio to transcribe",
                             hint="Hold the button while you speak, "
                                  "then release.",
                             retryable=True)
        wav = pcm16_to_wav(pcm)
        with tempfile.TemporaryDirectory() as tmp:
            audio_path = str(Path(tmp) / "ptt.wav")
            Path(audio_path).write_bytes(wav)
            cmd = [self.binary, "-m", self.model_path, "-f", audio_path,
                   "--output-txt", "--output-file",
                   str(Path(tmp) / "out")]
            # 1.3b: pinned language banned — auto per segment,
            # region vocab bias via --prompt. whisper.cpp gives no
            # confidence, so repair cannot fire on this fallback;
            # that limit is stated, not hidden.
            cmd += ["-l", "auto", "--prompt", stt_bias_prompt(None)]
            try:
                # No visible console for the whisper binary.
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=120, check=False,
                                   creationflags=getattr(
                                       subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise VoiceError(
                    "Local STT timed out after 120 s",
                    hint="Retry once; if it keeps timing out, the "
                         "audio may be too long — keep turns short.",
                    retryable=True) from exc
            if r.returncode != 0:
                raise VoiceError(
                    f"whisper.cpp failed (exit {r.returncode})",
                    hint="Check the whisper.cpp binary and model path "
                         "in the PC setup doc.",
                    retryable=True)
            text = (Path(tmp) / "out.txt").read_text(
                encoding="utf-8", errors="replace").strip()
        # No confidence from whisper.cpp: repair cannot fire on
        # this fallback — stated in the result, not hidden. An
        # empty transcript still repairs (never a silent guess).
        empty = not text.strip()
        return {"text": text, "language": None, "languages": [],
                "segments": [], "repair_needed": empty,
                "repair_reason": "empty_transcript" if empty else "",
                "repair_prompt": STT_REPAIR_PROMPT if empty else "",
                "confidence": {"detect_prob": None,
                               "avg_logprob": None},
                "weak_voice": {"applied": False}}


def _find_piper_binary() -> str:
    """Locate the Piper CLI: PATH first, then beside sys.executable.

    ``pip install piper-tts`` puts ``piper.exe`` (Windows) / ``piper``
    in the venv Scripts/bin dir next to the python running Dot, but
    that dir is not on PATH when Dot is launched outside an activated
    venv — PATH-only lookup then reports Piper missing while it is
    installed, and live TTS stays unavailable.
    """
    found = shutil.which("piper")
    if found:
        return found
    if sys.executable:
        exe_dir = Path(sys.executable).parent
        for name in ("piper.exe", "piper"):
            candidate = exe_dir / name
            if candidate.is_file():
                return str(candidate)
    return ""


class PiperEngine:
    """TTS via the Piper CLI (primary). Shells to the local ``piper``
    binary with a voice ``.onnx`` + ``.onnx.json`` pair from the
    voices dir. Piper phonemises with espeak-ng, bundled with the
    binary — no network, no cloud voice."""

    def __init__(self, voices_dir: str | Path,
                 binary: str | None = None) -> None:
        self.voices_dir = Path(voices_dir)
        self.binary = binary or _find_piper_binary()

    @property
    def describe(self) -> dict:
        return {"engine": "piper", "installed": bool(self.binary),
                "voices_dir": str(self.voices_dir),
                "local_only": True}

    def _voice_files(self, voice_id: str) -> tuple[Path, Path]:
        model = self.voices_dir / f"{voice_id}.onnx"
        config = self.voices_dir / f"{voice_id}.onnx.json"
        missing = [str(p) for p in (model, config) if not p.exists()]
        if missing:
            # G7 live proof 2026-12-18: stored reply_language=en
            # resolves to en_US-lessac-medium, but only Rohan
            # (hi_IN-rohan-medium, Teji's pick) is downloaded, so
            # every live reply died here and the user heard silence.
            # With exactly ONE downloaded voice there is no ambiguity:
            # that voice speaks. Zero or several stays an honest
            # failure below — never a guessed voice.
            downloaded = available_voices(self.voices_dir.parent)
            if len(downloaded) == 1:
                sole = downloaded[0]
                return (self.voices_dir / f"{sole}.onnx",
                        self.voices_dir / f"{sole}.onnx.json")
            raise VoiceError(
                f"Piper voice '{voice_id}' is not downloaded yet",
                hint="Download the voice files into the voices dir "
                     "(see docs/local-voice-setup.md). Missing: "
                     + ", ".join(missing),
                retryable=False)
        return model, config

    def build_command(self, voice_id: str, preset, out_path: str):
        """Piper CLI command; V5 preset speed/pause ride as
        --length-scale / --sentence-silence (pitch is PCM-side)."""
        model = self.voices_dir / f"{voice_id}.onnx"
        config = self.voices_dir / f"{voice_id}.onnx.json"
        cmd = [self.binary, "--model", str(model), "--config",
               str(config), "--output_file", out_path]
        if preset is not None:
            cmd += ["--length-scale", f"{preset.length_scale:.6f}",
                    "--sentence-silence", f"{preset.pause_s:.3f}"]
        return cmd

    def synthesize(self, text: str, voice_id: str,
                   preset=None) -> bytes:
        if not self.binary:
            raise VoiceError(
                "Piper is not installed",
                hint="Install it: pip install piper-tts (see "
                     "docs/local-voice-setup.md).",
                retryable=False)
        if not text.strip():
            raise VoiceError("Nothing to speak",
                             hint="Ask Dot something first, then read "
                                  "the reply aloud.",
                             retryable=False)
        model, config = self._voice_files(voice_id)
        with tempfile.TemporaryDirectory() as tmp:
            out_path = str(Path(tmp) / "reply.wav")
            cmd = self.build_command(voice_id, preset, out_path)
            # _voice_files may have resolved the sole downloaded
            # voice (Rohan) — keep that model/config, not voice_id's.
            cmd[cmd.index("--model") + 1] = str(model)
            cmd[cmd.index("--config") + 1] = str(config)
            try:
                # No visible console for the Piper binary.
                # PYTHONUTF8: the Piper CLI is a Python program that
                # reads stdin with the Windows locale encoding
                # (cp1252), so UTF-8 Devanagari became surrogates
                # and espeak crashed (exit 1, no audio — G7 live
                # proof 2026-12-18). Forcing UTF-8 mode makes the
                # same reply synthesize cleanly.
                env = {**os.environ, "PYTHONUTF8": "1",
                       "PYTHONIOENCODING": "utf-8"}
                r = subprocess.run(cmd, input=text.encode("utf-8"),
                                   capture_output=True, timeout=120,
                                   check=False, env=env,
                                   creationflags=getattr(
                                       subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise VoiceError(
                    "Local TTS timed out after 120 s",
                    hint="Retry once with a shorter reply.",
                    retryable=True) from exc
            if r.returncode != 0:
                raise VoiceError(
                    f"Piper failed (exit {r.returncode}): "
                    f"{r.stderr.decode('utf-8', 'replace')[:200]}",
                    hint="Check the Piper install and voice files in "
                         "the PC setup doc.",
                    retryable=True)
            return Path(out_path).read_bytes()


class KokoroEngine:
    """TTS via Kokoro — BLOCKED, by the spike's finding, not by a
    guess. The Kokoro model on the PC is bit-perfect (SHA256 matches
    the HF LFS oid) and onnxruntime is current (1.24.4), yet the
    model still crashes onnxruntime natively (exit 5). Re-downloads
    do not help. This class exists so the status endpoint says so
    plainly instead of pretending Kokoro works — it becomes real
    only after Teji approves the onnxruntime repair."""

    @property
    def describe(self) -> dict:
        return {"engine": "kokoro", "installed": False,
                "reason": "BLOCKED: onnxruntime 1.24.4 crashes natively "
                          "(exit 5) on the bit-perfect Kokoro model "
                          "(Nov 23 spike).",
                "hint": "Needs Teji's go to repair/reinstall "
                        "onnxruntime on the PC (spike decision #2). "
                        "Piper is the working local TTS until then.",
                "local_only": True}

    def synthesize(self, text: str, voice_id: str) -> bytes:
        raise VoiceError(
            "Kokoro is blocked: onnxruntime crashes on its model",
            hint=self.describe["hint"], retryable=False)


def _best_device() -> str:
    """'cuda' when ctranslate2 can see a GPU, else 'cpu'. Never
    raises — detection failure means CPU, reported honestly."""
    with contextlib.suppress(ImportError, OSError, RuntimeError):
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    return "cpu"


# --- detection + registry -------------------------------------------------


def detect_engines(data_dir: str | Path) -> dict:
    """Probe which local engines exist on THIS machine — imports and
    binaries only, no model loads, no network. The pane shows this
    so "local voice" is never claimed when nothing is installed."""
    data_dir = Path(data_dir)
    voices_dir = data_dir / "voices"
    faster = importlib.util.find_spec("faster_whisper") is not None
    piper_bin = _find_piper_binary() or None
    whisper_bin = shutil.which("whisper-cli")
    voices = {}
    for reply_lang, voice_id in REPLY_TO_PIPER_VOICE.items():
        model = voices_dir / f"{voice_id}.onnx"
        config = voices_dir / f"{voice_id}.onnx.json"
        voices[reply_lang] = {
            "voice_id": voice_id,
            "downloaded": model.exists() and config.exists(),
        }
    stt = {
        "engine": "faster-whisper" if faster else (
            "whisper.cpp" if whisper_bin else "none"),
        "installed": faster or bool(whisper_bin),
        "model": STT_MODEL,
        "device": _best_device() if faster else None,
        "local_only": True,
    }
    if not stt["installed"]:
        stt["reason"] = ("No local STT engine installed "
                         "(faster-whisper or whisper.cpp).")
        stt["hint"] = ("pip install faster-whisper — see "
                       "docs/local-voice-setup.md.")
    tts = {
        "engine": "piper",
        "available_voices": available_voices(data_dir),
        "installed": bool(piper_bin) and any(
            v["downloaded"] for v in voices.values()),
        "binary": bool(piper_bin),
        "voices": voices,
        "local_only": True,
        "kokoro": KokoroEngine().describe,
    }
    if not tts["installed"]:
        tts["reason"] = ("Piper is not installed or no Piper voice "
                         "is downloaded yet.")
        tts["hint"] = ("pip install piper-tts, then download a voice "
                       "— see docs/local-voice-setup.md.")
    return {"stt": stt, "tts": tts, "vad": silero_vad.vad_status(data_dir),
            "local_only": True, "voices_dir": str(voices_dir)}


@dataclass
class EngineRegistry:
    """The engines for one data dir. Models load lazily on first
    use and stay loaded for the process lifetime (a whisper load
    costs seconds — it must not reload per turn)."""

    data_dir: str | Path
    stt: SttEngine | None = None
    tts: TtsEngine | None = None

    def __post_init__(self) -> None:
        status = detect_engines(self.data_dir)
        if self.stt is None:
            if importlib.util.find_spec("faster_whisper") is not None:
                self.stt = FasterWhisperEngine()
            elif shutil.which("whisper-cli"):
                self.stt = WhisperCppEngine()
            else:
                self.stt = UnavailableEngine(
                    "stt", status["stt"].get("reason", "No STT engine."),
                    status["stt"].get("hint", ""))
        if self.tts is None:
            piper_bin = _find_piper_binary()
            if piper_bin:
                self.tts = PiperEngine(Path(self.data_dir) / "voices",
                                       binary=piper_bin)
            else:
                self.tts = UnavailableEngine(
                    "tts", status["tts"].get("reason", "No TTS engine."),
                    status["tts"].get("hint", ""))

    def status(self) -> dict:
        """What the pane shows: engine, model, installed or the
        reason it is not — never a claim of local voice that is not
        installed."""
        status = detect_engines(self.data_dir)
        status["stt"].update(self.stt.describe)
        status["tts"].update({k: v for k, v in self.tts.describe.items()
                              if k not in ("voices",)})
        return status


_REGISTRIES: dict[str, EngineRegistry] = {}


def get_registry(data_dir: str | Path) -> EngineRegistry:
    """One registry per data dir, cached for the process lifetime
    (models stay loaded). Tests replace entries in
    ``local_voice._REGISTRIES`` or pass a fake engine to
    :class:`EngineRegistry` directly."""
    key = str(data_dir)
    if key not in _REGISTRIES:
        _REGISTRIES[key] = EngineRegistry(data_dir)
    return _REGISTRIES[key]


# --- G7 Jarvis: live-voice registry wiring --------------------------------
# live_voice has its own engine pair (register_engines) that nothing
# in production ever called, so the live socket always refused even
# with Piper+whisper installed. These adapters bridge the local
# engines to the live protocols; wire_live_engines() registers them
# ONLY when both engines are really installed — otherwise the live
# path stays honestly unavailable. Local only, no cloud fallback.


class LiveSttAdapter:
    """local SttEngine -> live_voice SpeechToText protocol."""

    def __init__(self, engine) -> None:
        self._engine = engine
        self.engine_name = engine.describe.get("engine", "local-stt")

    def transcribe(self, audio: bytes, sample_rate: int,
                   language: str) -> str:
        # 1.3b: never pin from settings — auto-detect per utterance.
        result = self._engine.transcribe(audio, None)
        if result.get("repair_needed"):
            raise VoiceError(
                result.get("repair_prompt") or STT_REPAIR_PROMPT,
                hint="Say it again in any language.",
                retryable=True)
        return result.get("text", "")


class LiveTtsAdapter:
    """local TtsEngine -> live_voice TextToSpeech protocol.

    Piper returns whole WAV; live wants PCM16 chunks. The browser
    voice name in settings is ignored — the reply-language Piper
    voice (Rohan for hi/hinglish) is what speaks."""

    def __init__(self, engine) -> None:
        self._engine = engine
        self.engine_name = engine.describe.get("engine", "local-tts")
        # V5: one normalizer per adapter so the <=3 LU jump clamp
        # works across consecutive replies, not just inside one.
        self._loudness = tts_expression.LoudnessNormalizer()
        self.last_emotion = "neutral-warm"

    def synthesize(self, text: str, voice: str, language: str):
        voice_id = resolve_tts_voice(
            language if language in REPLY_LANGUAGES else "en")
        # V5 expression: emotion preset + max one filler, then
        # streaming chunks (first <=42 chars) synthesized one by
        # one so first audio plays before the rest exists.
        emotion = tts_expression.detect_emotion(text)
        self.last_emotion = emotion
        preset = tts_expression.PRESETS[emotion]
        spoken = tts_expression.add_filler(text, emotion=emotion)
        for chunk in tts_expression.split_streaming_chunks(spoken):
            try:
                wav = self._engine.synthesize(chunk, voice_id,
                                              preset=preset)
            except TypeError:
                wav = self._engine.synthesize(chunk, voice_id)
            # Piper medium voices (Rohan) output 22050 Hz WAV; the
            # live protocol is 16000 Hz PCM16 — resample locally.
            pcm = wav_to_pcm16(wav, resample=True)
            pcm = tts_expression.pitch_shift_pcm(
                pcm, preset.pitch_semitones)
            pcm = self._loudness.normalize_pcm(pcm)
            step = SAMPLE_RATE  # ~0.5 s of PCM16 per chunk
            for i in range(0, len(pcm), step):
                yield pcm[i:i + step]


def wire_live_engines(data_dir, registry=None, register=None) -> bool:
    """Register local engines into live_voice when truly installed.

    Returns True only when both STT and TTS are real installed
    engines (and, for Piper, at least one voice is downloaded).
    Never raises into startup."""
    try:
        reg = registry or get_registry(data_dir)
        if isinstance(reg.stt, UnavailableEngine) or isinstance(
                reg.tts, UnavailableEngine):
            return False
        if not reg.stt.describe.get("installed") or not (
                reg.tts.describe.get("installed")):
            return False
        if isinstance(reg.tts, PiperEngine) and not available_voices(
                data_dir):
            return False
        if register is None:
            from .live_voice import register_engines as register
        register(LiveSttAdapter(reg.stt), LiveTtsAdapter(reg.tts))
        return True
    except Exception:  # noqa: BLE001 - wiring must never break startup
        return False


# --- echo-cancel: playback-state mic gate (2.13) ---------------------------

# Mic-frame routing while Dot is speaking. The spike proved a
# software AEC (NLMS) makes live echo LOUDER (-4 to -10 dB) and
# AEC3 has no Windows wheel — so the guard does not try to
# subtract echo at all. It routes: while Dot speaks, frames go
# ONLY to the energy gate (barge-in); STT never sees them, so it
# cannot start a false turn on Dot's own voice. After playback
# ends, a 300 ms tail absorbs the speaker ring-out, then frames
# forward to STT again. Full-duplex live conversation is lane I's
# work; this guard is what makes PTT + read-aloud safe today.
STATE_GATED = "gated"
STATE_FORWARD = "forward"
STATE_INTERRUPT = "interrupt"


@dataclass
class EchoGuard:
    """Playback-state mic gate + barge-in energy gate, together.

    ``feed_mic`` returns one of ``gated`` (Dot speaking — frame
    counted, never forwarded), ``forward`` (Dot silent — frame is
    the caller's to send to STT), or ``interrupt`` (the energy
    gate tripped on a real human voice over Dot's speech — the
    caller stops playback and confirms, per voice.py).
    ``false_turns`` counts turns forwarded while speaking. It is
    0 by construction — the counter exists so the measurement can
    prove it instead of asserting it.
    """

    controller: BargeInController = field(
        default_factory=BargeInController)
    echo_gain: float = ECHO_GAIN
    tail_s: float = ECHO_TAIL_S
    speaking: bool = False
    frames_gated: int = 0
    frames_forwarded: int = 0
    false_turns: int = 0
    interrupts: int = 0
    _tail_until: float = field(default=0.0, init=False, repr=False)

    def start_playback(self) -> None:
        """Dot started speaking (TTS audio or browser speech)."""
        self.speaking = True
        self.controller.start_speaking()

    def end_playback(self) -> None:
        """Dot stopped speaking: tail first, then the mic re-opens."""
        self.speaking = False
        self._tail_until = time.monotonic() + self.tail_s
        self.controller.finish_speaking()

    @property
    def _in_tail(self) -> bool:
        return (not self.speaking
                and time.monotonic() < self._tail_until)

    def feed_mic(self, mic_frame: bytes, echo_rms: float) -> str:
        """Route one mic frame. ``echo_rms`` is the playback
        reference level (0.0 when Dot is silent)."""
        if self.speaking or self._in_tail:
            self.frames_gated += 1
            if self.speaking:
                event = self.controller.feed_mic(mic_frame, echo_rms)
                if event is not None:
                    self.interrupts += 1
                    return STATE_INTERRUPT
            return STATE_GATED
        self.frames_forwarded += 1
        return STATE_FORWARD

    def note_false_turn(self) -> None:
        """Call if a turn ever reaches STT while Dot is speaking —
        that would be a guard bug, and it is counted, not hidden."""
        self.false_turns += 1

    def status(self) -> dict:
        return {
            "speaking": self.speaking,
            "frames_gated": self.frames_gated,
            "frames_forwarded": self.frames_forwarded,
            "false_turns": self.false_turns,
            "interrupts": self.interrupts,
            "echo_gain": self.echo_gain,
            "tail_s": self.tail_s,
            "design": ("playback-state mic gate + energy-gated "
                       "barge-in (voice.py); no software AEC — the "
                       "Nov 23 spike proved NLMS AEC makes live echo "
                       "louder"),
        }


def measure_echo_false_turns(seconds: float = 300.0,
                             echo_rms: float = 0.2,
                             frame_ms: int = 20) -> dict:
    """Measure the guard's false-turn rate on synthetic Dot-only
    audio — the same 5-minute window the spike used.

    Stream: Dot speaks continuously; the mic hears exactly the
    calibrated echo level (playback RMS x echo gain, 0.0388) for
    ``seconds``. Count how many frames the guard forwards to STT
    while Dot is speaking (each forwarded frame while speaking
    would be a false turn's raw material). Returns the measured
    count next to the spike's measured baseline (8-37 per 5 min
    with NLMS AEC) so the improvement is a measurement, not a
    claim. This is SYNTHETIC audio on the VM — the live-room
    re-measurement on Teji's PC is still owed (see the PC test
    plan in docs/local-voice-setup.md).
    """
    from .voice import constant_frame

    guard = EchoGuard()
    guard.start_playback()
    frame = constant_frame(echo_rms * guard.echo_gain)
    frames = int(seconds * 1000 / frame_ms)
    forwarded_while_speaking = 0
    for _ in range(frames):
        if guard.feed_mic(frame, echo_rms) == STATE_FORWARD:
            forwarded_while_speaking += 1
    guard.end_playback()
    leaked = forwarded_while_speaking > 0
    return {
        "minutes": seconds / 60.0,
        "frames": frames,
        "frames_gated": guard.frames_gated,
        "forwarded_while_speaking": forwarded_while_speaking,
        # Frames are not turns: a turn needs sustained forwarded
        # audio. Zero leaked frames means zero false turns, exactly.
        # Any leak at all is a guard failure, not a countable number
        # of turns — so it reports as a failure, not a rate.
        "false_turns_measured": 0 if not leaked else None,
        "guard_failed": leaked,
        "synthetic": True,
        "spike_baseline_false_turns_per_5min": dict(
            SPIKE_FALSE_TURNS_PER_5MIN),
        "spike_baseline_raw_mic_1min": SPIKE_FALSE_TURNS_RAW_1MIN,
        "verdict": ("0 false turns on synthetic Dot-only audio at "
                    "the calibrated echo gain — the guard forwards "
                    "nothing to STT while Dot speaks. Live-room "
                    "re-measurement on the PC still owed."
                    if not leaked else
                    "GUARD FAILED: mic frames leaked to STT while "
                    "Dot was speaking — do not ship."),
    }


# --- push-to-talk mic path (2.7, engine side) ------------------------------


class MicSource(Protocol):
    """A live mic. The PC implementation is :class:`LocalMicSource`;
    tests feed :class:`PushToTalkSession` directly."""

    def start(self) -> None: ...
    def read_frame(self) -> bytes: ...
    def stop(self) -> None: ...


class LocalMicSource:
    """PC mic via sounddevice (lazy import — the package is
    optional, and the VM has no mic). 16 kHz mono PCM16, 20 ms
    frames. Raises :class:`VoiceError` with the install hint when
    sounddevice is missing, instead of crashing the pane."""

    def __init__(self, sample_rate: int = SAMPLE_RATE,
                 frame_ms: int = 20) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self._stream = None

    def start(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise VoiceError(
                "Microphone input needs the 'sounddevice' package",
                hint="pip install sounddevice — see "
                     "docs/local-voice-setup.md.",
                retryable=False) from exc
        self._stream = sd.RawInputStream(
            samplerate=self.sample_rate, channels=1,
            dtype="int16", blocksize=self.sample_rate * self.frame_ms
            // 1000)
        self._stream.start()

    def read_frame(self) -> bytes:
        if self._stream is None:
            raise VoiceError("Microphone is not started",
                             hint="Start push-to-talk first.",
                             retryable=True)
        data, _ = self._stream.read(
            self.sample_rate * self.frame_ms // 1000)
        return bytes(data)

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None


@dataclass
class PushToTalkSession:
    """One hold-to-talk turn, engine side (2.7).

    The caller feeds 20 ms PCM16 frames while the user holds the
    button. The turn ends on bounded silence (2.5 s — the spike's
    endpointing), on release, or at the 120 s cap. ``result()``
    returns the audio for STT plus how the turn ended. Audio is
    NEVER stored — it goes straight to STT (voice recording is a
    different lane's work).

    ``vad`` (Part E G40): a VAD object with ``is_speech(frame)``
    (see :mod:`ora_dot.silero_vad`). When given, speech/silence is
    the VAD's call, not the energy threshold's — a loud TV is not
    speech to Silero. When None, the energy threshold decides
    (back-compat; ``result()["vad"]`` says which was used).
    """

    silence_end_s: float = PTT_SILENCE_END_S
    min_speech_s: float = PTT_MIN_SPEECH_S
    max_s: float = PTT_MAX_S
    frame_ms: int = 20
    min_rms: float = 0.005
    vad: object | None = None
    frames: list[bytes] = field(default_factory=list, init=False)
    ended_by: str | None = field(default=None, init=False)
    _speech_frames: int = field(default=0, init=False, repr=False)
    _silent_frames: int = field(default=0, init=False, repr=False)
    _released: bool = field(default=False, init=False, repr=False)

    @property
    def duration_s(self) -> float:
        return len(self.frames) * self.frame_ms / 1000.0

    @property
    def speech_s(self) -> float:
        return self._speech_frames * self.frame_ms / 1000.0

    @property
    def vad_name(self) -> str:
        if self.vad is None:
            return "energy"
        return getattr(self.vad, "engine", "unknown")

    def _is_speech_frame(self, mic_frame: bytes) -> bool:
        if self.vad is not None:
            # A broken VAD must never kill the turn: fall back
            # to the energy threshold for this frame.
            with contextlib.suppress(ValueError, RuntimeError, OSError):
                return bool(self.vad.is_speech(mic_frame))
            return pcm16_rms(mic_frame) >= self.min_rms
        return pcm16_rms(mic_frame) >= self.min_rms

    def feed(self, mic_frame: bytes) -> str | None:
        """Feed one frame. Returns ``"silence"`` / ``"timeout"``
        the moment the turn ends itself, else None. After the turn
        ends, further frames are ignored."""
        if self.ended_by is not None:
            return self.ended_by
        self.frames.append(mic_frame)
        if self._is_speech_frame(mic_frame):
            self._speech_frames += 1
            self._silent_frames = 0
        else:
            self._silent_frames += 1
        if self.duration_s >= self.max_s:
            self.ended_by = "timeout"
            return self.ended_by
        if (self.speech_s >= self.min_speech_s
                and self._silent_frames * self.frame_ms / 1000.0
                >= self.silence_end_s):
            self.ended_by = "silence"
            return self.ended_by
        return None

    def release(self) -> str:
        """The user let go of the button: the turn ends now."""
        if self.ended_by is None:
            self.ended_by = "release"
        self._released = True
        return self.ended_by

    def result(self) -> dict:
        """The turn's audio + how it ended. Too-short turns (a tap,
        under 0.3 s of speech) are refused with a plain reason —
        they are noise, not a question."""
        if self.speech_s < self.min_speech_s:
            raise VoiceError(
                "Too short to hear — under 0.3 s of speech",
                hint="Hold the button while you speak the whole "
                     "question, then release.",
                retryable=True)
        return {
            "audio": b"".join(self.frames),
            "duration_s": round(self.duration_s, 2),
            "speech_s": round(self.speech_s, 2),
            "ended_by": self.ended_by or "release",
            "vad": self.vad_name,
        }
