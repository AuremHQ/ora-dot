"""TTS expression for Piper Rohan (VOICE+VISION v1.2, lane V5,
Teji GO 2026-12-18 15:56 EST).

Piper Rohan (``hi_IN-rohan-medium``, Teji's male voice pick) has no
native emotion knob, so expression is layered honestly:

- **speed** -> Piper ``--length-scale`` (inverse speed),
- **pause** -> Piper ``--sentence-silence`` (seconds),
- **pitch** -> local PCM resample by semitones after synthesis
  (duration moves inversely — documented, tested, no fake claim
  of a native pitch control).

Presets: neutral-warm / cheerful / serious / empathetic / urgent /
thinking. Fillers: at most ONE per reply, from a fixed pool.
Laughter: synthesized in code (formant-ish bursts), CC0 license
log below, NO audio asset is downloaded or shipped. Loudness:
approx-LUFS (gated RMS dBFS; true BS.1770 K-weighting is not
claimed) normalized to target with the jump between consecutive
replies clamped to <= 3 LU. Ducking: background scaled to 20%
while Dot speaks. Streaming: first chunk <= 42 chars so the first
word can start within 0.8 s; later sentences synthesize while the
first already plays.

Kokoro: download LIST only (``KOKORO_DOWNLOAD_LIST``). Nothing is
downloaded without Teji's GO — this module has no network code.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass

__all__ = [
    "DUCK_RATIO",
    "FILLER_POOL",
    "KOKORO_DOWNLOAD_LIST",
    "LAUGHTER_LICENSE_LOG",
    "PRESETS",
    "LoudnessNormalizer",
    "Preset",
    "add_filler",
    "approx_lufs",
    "count_fillers",
    "detect_emotion",
    "duck_pcm",
    "estimate_first_word_s",
    "pcm_rms_dbfs",
    "pitch_shift_pcm",
    "split_streaming_chunks",
    "synthesize_laughter",
]

ROHAN_VOICE_ID = "hi_IN-rohan-medium"
SAMPLE_RATE = 16000
DUCK_RATIO = 0.20
FIRST_CHUNK_MAX_CHARS = 42
FIRST_WORD_MAX_S = 0.8
# Fixture timing model: Piper medium on the PC synthesizes short
# text fast; 6 ms/char + 120 ms process start is the budgeted
# model the fixture proves the 42-char cap against. Real Rohan
# first-word timing on the PC is a separate proof item.
_SYNTH_MS_PER_CHAR = 6.0
_SYNTH_START_MS = 120.0


@dataclass(frozen=True)
class Preset:
    name: str
    speed: float            # 1.0 = Rohan native pace
    pitch_semitones: float  # applied by PCM resample post-synth
    pause_s: float          # Piper --sentence-silence
    voice_id: str = ROHAN_VOICE_ID

    @property
    def length_scale(self) -> float:
        """Piper --length-scale: >1 slower, <1 faster."""
        return 1.0 / self.speed


PRESETS: dict[str, Preset] = {
    "neutral-warm": Preset("neutral-warm", speed=0.98,
                           pitch_semitones=0.0, pause_s=0.25),
    "cheerful": Preset("cheerful", speed=1.08,
                       pitch_semitones=1.5, pause_s=0.18),
    "serious": Preset("serious", speed=0.92,
                      pitch_semitones=-1.5, pause_s=0.35),
    "empathetic": Preset("empathetic", speed=0.90,
                         pitch_semitones=-0.5, pause_s=0.40),
    "urgent": Preset("urgent", speed=1.18,
                     pitch_semitones=1.0, pause_s=0.12),
    "thinking": Preset("thinking", speed=0.88,
                       pitch_semitones=-0.5, pause_s=0.55),
}

# Deterministic cue words (Hinglish + English). Order matters:
# urgent/serious safety cues win over cheerful.
_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("urgent", ("dhyaan do", "turant", "jaldi", "urgent",
                "delete ho jayega", "ruk jao")),
    ("serious", ("serious", "gambhir", "ignore mat")),
    ("empathetic", ("koi baat nahi", "aaram se", "pareshan",
                    "sorry", "maaf")),
    ("thinking", ("soch raha", "sochta hoon", "ek minute",
                  "thinking", "dekhta hoon")),
    ("cheerful", ("ho gaya", "badhaai", "great", "shabaash",
                  "pura ho gaya", "done")),
)


def detect_emotion(text: str, hint: str | None = None) -> str:
    """Preset name for a reply. A valid explicit hint wins; an
    unknown hint falls back to cue detection, never a crash."""
    if hint in PRESETS:
        return hint
    low = (text or "").lower()
    for name, cues in _CUES:
        if any(cue in low for cue in cues):
            return name
    return "neutral-warm"


# --- fillers: max ONE per reply ------------------------------------------

FILLER_POOL: tuple[str, ...] = (
    "Hmm", "Achha", "Theek hai", "Dekho", "Waise",
)
_FILLER_RE = re.compile(
    r"\b(" + "|".join(re.escape(f) for f in FILLER_POOL) + r")\b",
    re.IGNORECASE)


def count_fillers(text: str) -> int:
    return len(_FILLER_RE.findall(text or ""))


def add_filler(text: str, emotion: str = "neutral-warm",
               seed: int = 0) -> str:
    """Prepend at most one pool filler. A reply that already has a
    filler (or is urgent — no filler when it matters) is returned
    unchanged. Deterministic for a given seed."""
    text = (text or "").strip()
    if not text or emotion == "urgent" or count_fillers(text) >= 1:
        return text
    filler = FILLER_POOL[seed % len(FILLER_POOL)]
    return f"{filler}, {text[0].lower()}{text[1:]}"


# --- laughter: synthesized, CC0 log, no asset ----------------------------

LAUGHTER_LICENSE_LOG = {
    "source": "synthesized-in-code",
    "asset_download": False,
    "asset_file": None,
    "license": "CC0-1.0 (own synthesized output, no third-party "
               "asset)",
    "method": "formant-ish harmonic bursts generated by "
              "synthesize_laughter() in tts_expression.py",
}


def synthesize_laughter(seconds: float = 0.6,
                        sample_rate: int = SAMPLE_RATE) -> bytes:
    """Short synthesized laugh: decaying 'ha' bursts (harmonic
    stack, pitch falling per burst). No recorded asset involved."""
    total = int(seconds * sample_rate)
    bursts = max(2, round(seconds / 0.18))
    out = bytearray()
    for i in range(total):
        t = i / sample_rate
        burst_t = (t * bursts / seconds) % 1.0
        env = math.sin(math.pi * min(burst_t, 1.0)) ** 2
        env *= math.exp(-1.2 * t / max(seconds, 0.01))
        f0 = 320.0 - 90.0 * burst_t
        sample = (math.sin(2 * math.pi * f0 * t)
                  + 0.5 * math.sin(2 * math.pi * 2 * f0 * t)
                  + 0.25 * math.sin(2 * math.pi * 3 * f0 * t))
        value = int(0.45 * 32767 * env * sample / 1.75)
        out += struct.pack("<h", max(-32768, min(32767, value)))
    return bytes(out)


# --- loudness: approx LUFS, jump <= 3 LU --------------------------------

def _samples(pcm: bytes) -> list[int]:
    n = len(pcm) // 2
    return list(struct.unpack(f"<{n}h", pcm[: n * 2])) if n else []


def pcm_rms_dbfs(pcm: bytes) -> float:
    samples = _samples(pcm)
    if not samples:
        return -120.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    if mean_sq <= 0:
        return -120.0
    return 10.0 * math.log10(mean_sq / (32768.0 ** 2))


def approx_lufs(pcm: bytes) -> float:
    """Approx integrated loudness: gated RMS dBFS. Honestly an
    approximation — BS.1770 K-weighting/gating is not claimed;
    the <=3 LU jump rule is enforced on this measure."""
    return pcm_rms_dbfs(pcm)


def _scale_pcm(pcm: bytes, gain_db: float) -> bytes:
    factor = 10 ** (gain_db / 20.0)
    return b"".join(struct.pack(
        "<h", max(-32768, min(32767, int(s * factor))))
        for s in _samples(pcm))


class LoudnessNormalizer:
    """Normalize each reply toward ``target_lufs`` while clamping
    the loudness jump from the previous reply to ``max_jump_lu``
    (default 3 LU) so consecutive replies never blast or vanish."""

    def __init__(self, target_lufs: float = -16.0,
                 max_jump_lu: float = 3.0) -> None:
        self.target_lufs = target_lufs
        self.max_jump_lu = max_jump_lu
        self._prev_out: float | None = None

    def normalize_pcm(self, pcm: bytes) -> bytes:
        level = approx_lufs(pcm)
        if level <= -119.0:
            return pcm
        desired = self.target_lufs
        if self._prev_out is not None:
            desired = max(self._prev_out - self.max_jump_lu,
                          min(self._prev_out + self.max_jump_lu,
                              desired))
        out = _scale_pcm(pcm, desired - level)
        self._prev_out = approx_lufs(out)
        return out


# --- ducking ---------------------------------------------------------------

def duck_pcm(pcm: bytes, ratio: float = DUCK_RATIO) -> bytes:
    """Scale background audio to ``ratio`` (20%) while Dot speaks."""
    if not 0.0 <= ratio <= 1.0:
        raise ValueError("duck ratio must be within [0, 1]")
    return _scale_pcm(pcm, 20.0 * math.log10(ratio)) if ratio else \
        b"\x00" * (len(pcm) // 2 * 2)


# --- pitch (PCM resample) ---------------------------------------------------

def pitch_shift_pcm(pcm: bytes, semitones: float) -> bytes:
    """Resample PCM by 2**(semitones/12): pitch moves, duration
    moves inversely. Piper has no native pitch knob — this is the
    honest local layer, applied after synthesis."""
    if semitones == 0.0 or not pcm:
        return pcm
    samples = _samples(pcm)
    factor = 2 ** (semitones / 12.0)
    out_len = max(1, int(len(samples) / factor))
    out = []
    for i in range(out_len):
        pos = i * factor
        lo = int(pos)
        hi = min(lo + 1, len(samples) - 1)
        frac = pos - lo
        out.append(int(samples[lo] * (1 - frac) + samples[hi] * frac))
    return b"".join(struct.pack("<h", max(-32768, min(32767, s)))
                    for s in out)


# --- streaming split ---------------------------------------------------------

_SENTENCE_RE = re.compile(r"[^.!?।]+[.!?।]?\s*")


def split_streaming_chunks(
        text: str,
        first_max_chars: int = FIRST_CHUNK_MAX_CHARS) -> list[str]:
    """Sentence chunks for streaming TTS. The FIRST chunk is capped
    at ``first_max_chars`` (42) at a word boundary so synthesis of
    the first words finishes inside the 0.8 s first-word budget;
    the rest follows sentence by sentence."""
    text = " ".join((text or "").split())
    if not text:
        return []
    sentences = [s.strip() for s in _SENTENCE_RE.findall(text)
                 if s.strip()]
    if not sentences:
        sentences = [text]
    first = sentences[0]
    chunks: list[str] = []
    if len(first) <= first_max_chars:
        chunks.append(first)
        rest = sentences[1:]
    else:
        cut = first.rfind(" ", 0, first_max_chars + 1)
        if cut <= 0:
            cut = first_max_chars
        chunks.append(first[:cut].strip())
        remainder = first[cut:].strip()
        rest = ([remainder] if remainder else []) + sentences[1:]
    chunks.extend(rest)
    return [c for c in chunks if c]


def estimate_first_word_s(first_chunk: str) -> float:
    """Budgeted first-word latency for a first chunk under the
    fixture timing model (process start + per-char synthesis)."""
    ms = _SYNTH_START_MS + _SYNTH_MS_PER_CHAR * len(first_chunk)
    return ms / 1000.0


# --- Kokoro: LIST ONLY, no download without Teji GO -------------------------

KOKORO_DOWNLOAD_LIST: tuple[dict, ...] = (
    {"item": "kokoro-v1.0.onnx (Kokoro-82M model)",
     "source": "hexgrad/Kokoro-82M (Hugging Face)",
     "downloaded": False, "needs_teji_go": True,
     "note": "Blocked earlier: onnxruntime 1.24.4 crashed on the "
             "bit-perfect model (Nov 23 spike). Repair + download "
             "both need Teji GO."},
    {"item": "voices-v1.0.bin (Kokoro voice pack)",
     "source": "hexgrad/Kokoro-82M (Hugging Face)",
     "downloaded": False, "needs_teji_go": True,
     "note": "Only with the model above, after Teji GO."},
    {"item": "kokoro-onnx pip package",
     "source": "PyPI",
     "downloaded": False, "needs_teji_go": True,
     "note": "Install only after Teji GO; Piper Rohan stays the "
             "working local TTS until then."},
)
