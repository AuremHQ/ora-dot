"""Silero VAD for Dot (lane E, Part E G40 — v2 2.13).

Why Silero VAD, and why this stack: the Nov 23 spike's own VAD runs
used exactly this — ``sherpa_onnx.VadModel`` with
``SileroVadModelConfig(model=silero_vad.onnx, threshold=0.5,
min_silence_duration=0.25, min_speech_duration=0.25,
window_size=512)`` (see ``spike_interrupt.py::load_vad``) — and the
spike's false-turn counts are VAD onset/offset segments on that
detector. So the primary runtime here is **sherpa-onnx**, the proven
one on Teji's PC, with a direct-**onnxruntime** path as fallback
(same model file, same 512-sample windows, same state threading —
interface verified against the Silero VAD v5/v6 ONNX spec: inputs
``input`` float32 ``[1, 512]``, ``state`` float32 ``[2, 1, 128]``,
``sr`` int64; outputs ``output`` speech probability, ``stateN``).
If neither runtime nor the model file is present, :class:`EnergyVad`
(a plain RMS threshold) is the honest fallback — reported as
``engine: "energy"``, never as Silero.

What VAD does in the voice path (G40 is "Silero VAD + echo cancel",
two layers, not one):

- :class:`EchoGuard` (local_voice.py) keeps Dot's own voice out of
  STT while Dot speaks (playback-state gate).
- VAD keeps NON-SPEECH out of STT: :func:`PushToTalkSession` ends
  turns on VAD silence, and the transcribe endpoint refuses audio
  with no VAD speech in it instead of sending silence to the STT
  engine. Barge-in's stage-2 confirm can also use
  :class:`VadConfirmDetector` (was there real speech in the buffered
  audio?) — it rejects silence/clicks, not coughs; keyword
  confirmation stays future work (lane I).

No network anywhere in this module: stdlib at import time, lazy
sherpa-onnx / onnxruntime / numpy imports only. The model file
(``silero_vad.onnx``, ~2 MB, MIT) lives under
``<data_dir>/models/`` — on Teji's PC it is already there in the
spike dir (``C:\\Users\\tejis\\live-voice-spike\\silero_vad.onnx``);
copy it, or download it from the Silero VAD releases (see
docs/local-voice-setup.md).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .voice import pcm16_rms

__all__ = [
    "EnergyVad",
    "OnnxRuntimeVad",
    "SileroVad",
    "VadConfirmDetector",
    "get_vad",
    "vad_status",
]

SAMPLE_RATE = 16000
# 32 ms Silero window at 16 kHz — the spike's VAD_WIN, and the
# trained window size. Off-spec windows run but score unreliably.
VAD_WINDOW_SAMPLES = 512
# The spike's threshold (load_vad): 0.5 speech probability.
VAD_THRESHOLD = 0.5
VAD_MIN_SILENCE_S = 0.25
VAD_MIN_SPEECH_S = 0.25
MODEL_FILENAME = "silero_vad.onnx"


def model_path_for(data_dir: str | Path) -> Path:
    """Where the Silero model file lives for a data dir."""
    return Path(data_dir) / "models" / MODEL_FILENAME


@dataclass
class VadResult:
    """What the VAD found in one clip: windows evaluated, how many
    were speech, how much speech, and the highest probability seen
    (None on the sherpa-onnx path — its VadModel answers bool only).
    """

    windows: int
    speech_windows: int
    speech_s: float
    max_probability: float | None

    @property
    def has_speech(self) -> bool:
        return self.speech_windows > 0


class SileroVad:
    """Silero VAD via sherpa-onnx — the runtime the Nov 23 spike
    proved on Teji's PC. Streaming: feed any length of PCM16; the
    class buffers to exact 512-sample windows and returns the latest
    window's decision (False until the first window completes).
    ``reset()`` starts a new stream (state zeroed).
    """

    engine = "silero"
    runtime = "sherpa-onnx"
    is_silero = True

    def __init__(self, model_path: str | Path,
                 threshold: float = VAD_THRESHOLD) -> None:
        self.model_path = Path(model_path)
        self.threshold = threshold
        self._vad = None
        self._buf = bytearray()

    @property
    def describe(self) -> dict:
        return {"engine": "silero", "runtime": "sherpa-onnx",
                "installed": self.model_path.exists(),
                "model_path": str(self.model_path),
                "threshold": self.threshold,
                "window_samples": VAD_WINDOW_SAMPLES,
                "local_only": True}

    def _load(self):
        if self._vad is None:
            if not self.model_path.exists():
                from .local_voice import VoiceError
                raise VoiceError(
                    "Silero VAD model is not downloaded yet",
                    hint=f"Copy silero_vad.onnx into "
                         f"{self.model_path.parent} — see "
                         f"docs/local-voice-setup.md.",
                    retryable=False)
            try:
                import sherpa_onnx
            except ImportError as exc:
                from .local_voice import VoiceError
                raise VoiceError(
                    "sherpa-onnx is not installed",
                    hint="pip install sherpa-onnx — see "
                         "docs/local-voice-setup.md.",
                    retryable=False) from exc
            cfg = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=str(self.model_path),
                    threshold=self.threshold,
                    min_silence_duration=VAD_MIN_SILENCE_S,
                    min_speech_duration=VAD_MIN_SPEECH_S,
                    window_size=VAD_WINDOW_SAMPLES),
                sample_rate=SAMPLE_RATE, num_threads=1, debug=False)
            self._vad = sherpa_onnx.VadModel.create(cfg)
        return self._vad

    def reset(self) -> None:
        self._buf.clear()
        if self._vad is not None:
            self._vad.reset()

    def is_speech(self, pcm16: bytes) -> bool:
        """Feed PCM16 bytes; True if the latest complete 512-sample
        window is speech. Partial windows are buffered, not dropped.
        The model loads (or fails plainly) on the first call, even
        before a full window is buffered — a missing model is never
        hidden behind a False.
        """
        vad = self._load()
        import numpy as np

        self._buf += pcm16
        win_bytes = VAD_WINDOW_SAMPLES * 2
        decision = False
        decided = False
        while len(self._buf) >= win_bytes:
            chunk = bytes(self._buf[:win_bytes])
            del self._buf[:win_bytes]
            samples = np.frombuffer(chunk, dtype=np.int16).astype(
                np.float32) / 32768.0
            decision = bool(vad.is_speech(samples))
            decided = True
        return decision if decided else False

    def probability(self, pcm16: bytes) -> float | None:
        """sherpa-onnx's VadModel answers bool only — no probability
        is exposed. Returns None (honestly) instead of inventing one.
        """
        self.is_speech(pcm16)
        return None

    def classify(self, pcm: bytes) -> VadResult:
        """Classify a whole clip: reset, feed it in windows, count
        the speech windows."""
        self.reset()
        win_bytes = VAD_WINDOW_SAMPLES * 2
        windows = 0
        speech = 0
        for i in range(0, len(pcm) - win_bytes + 1, win_bytes):
            windows += 1
            if self.is_speech(pcm[i:i + win_bytes]):
                speech += 1
        return VadResult(windows=windows, speech_windows=speech,
                         speech_s=round(
                             speech * VAD_WINDOW_SAMPLES / SAMPLE_RATE,
                             3),
                         max_probability=None)


class OnnxRuntimeVad:
    """Silero VAD via raw onnxruntime — fallback when sherpa-onnx
    is absent. Same model file, same 512-sample windows, same
    ``[2, 1, 128]`` LSTM state threaded between calls. Exposes the
    speech probability, unlike the sherpa path. The PC's
    onnxruntime 1.24.4 crashes on the Kokoro model — that says
    nothing about this model (different graph), but if this path
    crashes on the PC the sherpa-onnx path is the one to use.
    """

    engine = "silero"
    runtime = "onnxruntime"
    is_silero = True

    def __init__(self, model_path: str | Path,
                 threshold: float = VAD_THRESHOLD) -> None:
        self.model_path = Path(model_path)
        self.threshold = threshold
        self._session = None
        self._state = None
        self._buf = bytearray()

    @property
    def describe(self) -> dict:
        return {"engine": "silero", "runtime": "onnxruntime",
                "installed": self.model_path.exists(),
                "model_path": str(self.model_path),
                "threshold": self.threshold,
                "window_samples": VAD_WINDOW_SAMPLES,
                "local_only": True}

    def _load(self):
        if self._session is None:
            if not self.model_path.exists():
                from .local_voice import VoiceError
                raise VoiceError(
                    "Silero VAD model is not downloaded yet",
                    hint=f"Copy silero_vad.onnx into "
                         f"{self.model_path.parent} — see "
                         f"docs/local-voice-setup.md.",
                    retryable=False)
            try:
                import onnxruntime as ort
            except ImportError as exc:
                from .local_voice import VoiceError
                raise VoiceError(
                    "onnxruntime is not installed",
                    hint="pip install onnxruntime — see "
                         "docs/local-voice-setup.md.",
                    retryable=False) from exc
            self._session = ort.InferenceSession(
                str(self.model_path),
                providers=["CPUExecutionProvider"])
            self._state = [[[0.0] * 128] * 1] * 2
        return self._session

    def reset(self) -> None:
        self._buf.clear()
        self._state = [[[0.0] * 128] * 1] * 2

    def _run_window(self, samples: list[float]) -> float:
        import numpy as np

        session = self._load()
        state = np.array(self._state, dtype=np.float32)
        out, state_n = session.run(
            None,
            {"input": np.array([samples], dtype=np.float32),
             "state": state,
             "sr": np.array(16000, dtype=np.int64)})
        self._state = state_n.tolist()
        return float(out[0][0])

    def probability(self, pcm16: bytes) -> float | None:
        """Feed PCM16 bytes; the probability of the latest complete
        window (None until the first window completes). The model
        loads (or fails plainly) on the first call, even before a
        full window is buffered.
        """
        self._load()
        self._buf += pcm16
        win_bytes = VAD_WINDOW_SAMPLES * 2
        prob: float | None = None
        while len(self._buf) >= win_bytes:
            chunk = bytes(self._buf[:win_bytes])
            del self._buf[:win_bytes]
            samples = [s / 32768.0 for s in struct.unpack(
                f"<{VAD_WINDOW_SAMPLES}h", chunk)]
            prob = self._run_window(samples)
        return prob

    def is_speech(self, pcm16: bytes) -> bool:
        prob = self.probability(pcm16)
        return bool(prob is not None and prob >= self.threshold)

    def classify(self, pcm: bytes) -> VadResult:
        self.reset()
        win_bytes = VAD_WINDOW_SAMPLES * 2
        windows = 0
        speech = 0
        max_prob = 0.0
        for i in range(0, len(pcm) - win_bytes + 1, win_bytes):
            windows += 1
            prob = self.probability(pcm[i:i + win_bytes])
            if prob is not None:
                max_prob = max(max_prob, prob)
                if prob >= self.threshold:
                    speech += 1
        return VadResult(windows=windows, speech_windows=speech,
                         speech_s=round(
                             speech * VAD_WINDOW_SAMPLES / SAMPLE_RATE,
                             3),
                         max_probability=round(max_prob, 3))


@dataclass
class EnergyVad:
    """Fallback VAD: plain RMS threshold. No model, no runtime —
    always available, honestly labelled ``engine: "energy"``.
    It cannot tell speech from a loud TV or a clap; it only keeps
    silence out of STT. Install the Silero model for the real thing.
    """

    min_rms: float = 0.005
    engine: str = field(default="energy", init=False)
    runtime: str = field(default="none", init=False)
    is_silero: bool = field(default=False, init=False)

    @property
    def describe(self) -> dict:
        return {"engine": "energy", "installed": True,
                "runtime": "none", "is_silero": False,
                "min_rms": self.min_rms, "local_only": True,
                "note": ("Energy fallback — install the Silero VAD "
                         "model for real speech detection.")}

    def reset(self) -> None:
        return None

    def is_speech(self, pcm16: bytes) -> bool:
        return pcm16_rms(pcm16) >= self.min_rms

    def probability(self, pcm16: bytes) -> float | None:
        return None

    def classify(self, pcm: bytes) -> VadResult:
        win_bytes = VAD_WINDOW_SAMPLES * 2
        windows = 0
        speech = 0
        for i in range(0, len(pcm) - win_bytes + 1, win_bytes):
            windows += 1
            if self.is_speech(pcm[i:i + win_bytes]):
                speech += 1
        return VadResult(windows=windows, speech_windows=speech,
                         speech_s=round(
                             speech * VAD_WINDOW_SAMPLES / SAMPLE_RATE,
                             3),
                         max_probability=None)


def vad_status(data_dir: str | Path) -> dict:
    """What the pane shows for VAD: Silero (which runtime, model
    downloaded?) or the energy fallback — never a claim of Silero
    when the model is not there."""
    model = model_path_for(data_dir)
    import importlib.util

    sherpa = importlib.util.find_spec("sherpa_onnx") is not None
    ort = importlib.util.find_spec("onnxruntime") is not None
    if model.exists() and (sherpa or ort):
        runtime = "sherpa-onnx" if sherpa else "onnxruntime"
        return {"engine": "silero", "installed": True,
                "runtime": runtime, "model_downloaded": True,
                "model_path": str(model),
                "threshold": VAD_THRESHOLD,
                "window_samples": VAD_WINDOW_SAMPLES,
                "local_only": True,
                "note": ("Same stack the Nov 23 spike used "
                         "(sherpa-onnx SileroVadModelConfig).")}
    reason = ("Silero VAD model is not downloaded yet."
              if not model.exists() else
              "Neither sherpa-onnx nor onnxruntime is installed.")
    return {"engine": "silero", "installed": False,
            "runtime": "sherpa-onnx" if sherpa else (
                "onnxruntime" if ort else "none"),
            "model_downloaded": model.exists(),
            "model_path": str(model),
            "threshold": VAD_THRESHOLD,
            "window_samples": VAD_WINDOW_SAMPLES,
            "local_only": True,
            "reason": reason,
            "hint": ("Copy silero_vad.onnx into the models dir "
                     "(already on the PC in the spike dir) and "
                     "pip install sherpa-onnx — see "
                     "docs/local-voice-setup.md."),
            "fallback": "energy"}


def get_vad(data_dir: str | Path, model_path: str | Path | None = None):
    """Best available VAD for a data dir: Silero (sherpa-onnx
    first, onnxruntime second) when the model file exists, else the
    energy fallback. Never raises for a missing model — the
    fallback IS the answer, reported honestly."""
    import importlib.util

    model = Path(model_path) if model_path else model_path_for(data_dir)
    if model.exists():
        if importlib.util.find_spec("sherpa_onnx") is not None:
            return SileroVad(model)
        if importlib.util.find_spec("onnxruntime") is not None:
            return OnnxRuntimeVad(model)
    return EnergyVad()


class VadConfirmDetector:
    """Stage-2 barge-in confirm (voice.KeywordDetector protocol):
    was there real SPEECH in the buffered mic audio? Rejects
    silence/clicks outright; a cough is speech-shaped to a VAD, so
    this is a weak confirm — keyword confirmation stays future
    work. Takes a VAD instance (usually from :func:`get_vad`)."""

    def __init__(self, vad=None) -> None:
        self.vad = vad or EnergyVad()

    def detect(self, audio: bytes, sample_rate: int) -> bool:
        if sample_rate != SAMPLE_RATE or not audio:
            return False
        return self.vad.classify(audio).has_speech
