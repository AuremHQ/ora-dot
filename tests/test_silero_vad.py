"""Tests for Silero VAD (lane E, Part E G40).

No sherpa-onnx, no onnxruntime, no model file on the VM: the Silero
paths must honestly report missing, and the energy fallback must
carry the work in tests. Real Silero behaviour is verified on the
PC (see docs/local-voice-setup.md) — the spike's own VAD runs used
this exact stack (sherpa-onnx VadModel, silero_vad.onnx, threshold
0.5, 512-sample windows).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import local_voice
from ora_dot.silero_vad import (
    EnergyVad,
    OnnxRuntimeVad,
    SileroVad,
    VadConfirmDetector,
    get_vad,
    vad_status,
)
from ora_dot.voice import constant_frame

TREE = Path(__file__).resolve().parents[1]


class FakeVad:
    """Deterministic VAD for PTT tests: speech iff the frame is loud
    AND the test says so (flag flips mid-test)."""

    engine = "fake"

    def __init__(self, speech: bool = True):
        self.speech = speech

    def is_speech(self, pcm16: bytes) -> bool:
        return self.speech

    def classify(self, pcm: bytes):
        from ora_dot.silero_vad import VadResult
        win_bytes = 512 * 2
        windows = max(0, len(pcm) // win_bytes)
        speech = windows if self.speech else 0
        return VadResult(windows=windows, speech_windows=speech,
                         speech_s=round(speech * 512 / 16000, 3),
                         max_probability=None)


def test_energy_vad_threshold_and_classify():
    vad = EnergyVad()
    assert vad.is_silero is False
    assert vad.is_speech(constant_frame(0.0)) is False
    assert vad.is_speech(constant_frame(0.3)) is True
    # 1 s of loud tone: 31 full 512-sample windows, all speech.
    result = vad.classify(constant_frame(0.3) * 50)
    assert result.windows == 31
    assert result.speech_windows == 31
    assert result.has_speech is True
    # 1 s of silence: windows, no speech.
    result = vad.classify(constant_frame(0.0) * 50)
    assert result.windows == 31
    assert result.speech_windows == 0
    assert result.has_speech is False


def test_vad_status_honest_on_vm_without_model(tmp_path):
    status = vad_status(tmp_path)
    assert status["engine"] == "silero"
    assert status["installed"] is False
    assert status["model_downloaded"] is False
    assert "reason" in status and "hint" in status
    assert status["fallback"] == "energy"
    assert status["threshold"] == 0.5
    assert status["window_samples"] == 512
    # And get_vad falls back to energy, never raising.
    vad = get_vad(tmp_path)
    assert isinstance(vad, EnergyVad)
    assert vad.is_silero is False


def test_silero_vad_missing_model_fails_plainly(tmp_path):
    vad = SileroVad(tmp_path / "models" / "silero_vad.onnx")
    assert vad.describe["installed"] is False
    assert vad.describe["runtime"] == "sherpa-onnx"
    try:
        vad.is_speech(constant_frame(0.3))
    except local_voice.VoiceError as exc:
        assert "not downloaded" in exc.reason
        assert exc.retryable is False
    else:
        raise AssertionError("Silero VAD ran without a model file")


def test_onnxruntime_vad_missing_model_fails_plainly(tmp_path):
    vad = OnnxRuntimeVad(tmp_path / "models" / "silero_vad.onnx")
    assert vad.describe["runtime"] == "onnxruntime"
    try:
        vad.is_speech(constant_frame(0.3))
    except local_voice.VoiceError as exc:
        assert "not downloaded" in exc.reason
    else:
        raise AssertionError("ONNX VAD ran without a model file")


def test_vad_confirm_detector_speech_vs_silence():
    detector = VadConfirmDetector(EnergyVad())
    loud = constant_frame(0.3) * 50  # 1 s of loud tone
    silent = constant_frame(0.0) * 50
    assert detector.detect(loud, 16000) is True
    assert detector.detect(silent, 16000) is False
    # Wrong sample rate or empty audio: no confirm, never a crash.
    assert detector.detect(loud, 8000) is False
    assert detector.detect(b"", 16000) is False


def test_ptt_endpointing_uses_vad_not_energy():
    # Fake VAD says "no speech" even for LOUD frames: the turn must
    # end up with zero speech and be refused — energy alone would
    # have called it speech. This proves VAD drives endpointing.
    session = local_voice.PushToTalkSession(vad=FakeVad(speech=False))
    for _ in range(50):
        assert session.feed(constant_frame(0.3)) is None
    session.release()
    try:
        session.result()
    except local_voice.VoiceError as exc:
        assert "Too short" in exc.reason
    else:
        raise AssertionError("VAD-silent turn was accepted")
    # Fake VAD says "speech": the same loud frames make a turn, and
    # the result names the VAD that decided.
    session = local_voice.PushToTalkSession(vad=FakeVad(speech=True))
    for _ in range(50):
        session.feed(constant_frame(0.3))
    session.release()
    result = session.result()
    assert result["speech_s"] == 1.0
    assert result["vad"] == "fake"
    # Default (no VAD): energy decides, and the result says so.
    session = local_voice.PushToTalkSession()
    for _ in range(50):
        session.feed(constant_frame(0.3))
    session.release()
    assert session.result()["vad"] == "energy"


def test_no_network_in_vad_path():
    """G40 keeps the privacy bar (9.3): no network import in the
    VAD module either."""
    src = (TREE / "backend" / "ora_dot" / "silero_vad.py").read_text(
        encoding="utf-8")
    for banned in ("import urllib", "import requests", "import httpx",
                   "import socket", "http.client", "urlopen"):
        assert banned not in src, f"network use in VAD path: {banned}"
