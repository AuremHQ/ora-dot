"""G7 Jarvis STT: FasterWhisperEngine handed faster-whisper a temp
WAV *path*, so faster-whisper decoded it through PyAV
(``av.open(..., metadata_errors=...)``). The PyAV build on Teji's PC
rejects that kwarg, so EVERY live-voice transcribe died with
"Local STT failed: open() got an unexpected keyword argument
'metadata_errors'" — Jarvis heard nothing, ever.

Fix: hand the model the PCM16 samples directly as a float32 array
(faster-whisper accepts np.ndarray). No temp file, no PyAV decode.
"""
import pathlib
import struct
import sys
import types

import pytest

# numpy ships with faster-whisper (requirements-voice.txt); a CI
# env without the voice extras skips instead of failing.
pytest.importorskip("numpy")

# Stub sibling modules so local_voice imports standalone in this tree.
for name, attrs in {
    "ora_dot.silero_vad": {"vad_status": lambda d: {"engine": "energy"}},
    "ora_dot.voice": {"BargeInController": object,
                      "pcm16_rms": lambda b: 0.0},
    "ora_dot.voice_settings": {
        "ASR_LANGUAGES": ("en-US", "en-IN", "hi-IN", "pa-IN"),
        "REPLY_LANGUAGES": ("en", "hi", "hinglish")},
}.items():
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules.setdefault(name, mod)
pkg = types.ModuleType("ora_dot")
pkg.__path__ = [str(pathlib.Path(__file__).resolve().parents[1]
                    / "backend" / "ora_dot")]
sys.modules.setdefault("ora_dot", pkg)

from ora_dot import local_voice as lv


class _Seg:
    text = " hello teji"


class _Info:
    language = "en"


class _FakeModel:
    """Records what transcribe() was handed. A path string means the
    PyAV decode route (the bug); samples mean the direct route."""

    def __init__(self):
        self.seen = None

    def transcribe(self, audio, language=None):
        self.seen = audio
        return [_Seg()], _Info()


def _engine_with_fake():
    eng = lv.FasterWhisperEngine.__new__(lv.FasterWhisperEngine)
    eng.model_name = "small"
    eng.device = "cpu"
    eng.compute_type = "int8"
    eng._model = _FakeModel()
    return eng


def test_stt_hands_samples_not_a_file_path():
    eng = _engine_with_fake()
    pcm = struct.pack("<4h", 0, 16384, -16384, 32767)
    out = eng.transcribe(pcm, "en")
    assert out["text"] == "hello teji"
    seen = eng._model.seen
    assert not isinstance(seen, (str, bytes, pathlib.Path)), (
        f"model got a path ({seen!r}) — PyAV decode route, the bug")
    vals = [float(v) for v in seen]
    assert len(vals) == 4
    assert abs(vals[1] - 0.5) < 0.01
    assert abs(vals[2] + 0.5) < 0.01
    assert abs(vals[3] - 1.0) < 0.01


def test_stt_odd_byte_pcm_does_not_crash():
    eng = _engine_with_fake()
    out = eng.transcribe(b"\x01\x02\x03", "en")
    assert out["text"] == "hello teji"
    assert len([float(v) for v in eng._model.seen]) == 1


class _CudaDeadModel:
    def transcribe(self, audio, language=None):
        raise RuntimeError(
            "Library cublas64_12.dll is not found or cannot be loaded")


def test_stt_cuda_dll_failure_falls_back_to_cpu():
    """GPU visible but cublas DLL missing on Teji's PC: encode died
    on cuda. One CPU retry, device flips to cpu honestly."""
    eng = _engine_with_fake()
    eng.device = "cuda"
    eng._model = _CudaDeadModel()
    cpu_model = _FakeModel()
    eng._make_model = lambda device: cpu_model
    pcm = struct.pack("<4h", 0, 16384, -16384, 32767)
    out = eng.transcribe(pcm, "en")
    assert out["text"] == "hello teji"
    assert eng.device == "cpu"
    assert cpu_model.seen is not None
