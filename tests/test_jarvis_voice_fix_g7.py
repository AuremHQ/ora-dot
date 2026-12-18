"""G7 Jarvis voice fix: Devanagari TTS crash + missing-voice silence.

Live proof 2026-12-18 on Teji's PC:
- Piper CLI reads stdin as cp1252 on Windows, so a Devanagari reply
  became surrogates and espeak crashed (exit 1, no audio). With
  PYTHONUTF8=1 the same text synthesized 130,604 bytes.
- Stored reply_language=en resolves to en_US-lessac-medium, which is
  not downloaded (only hi_IN-rohan-medium is), so every live reply
  failed TTS and the user heard silence. With exactly one downloaded
  voice, that voice (Rohan, Teji's pick) must speak instead.
"""
import pathlib
import sys
import types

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


def _voices_dir(tmp_path, voice_ids):
    voices = tmp_path / "voices"
    voices.mkdir()
    for vid in voice_ids:
        (voices / f"{vid}.onnx").write_bytes(b"model")
        (voices / f"{vid}.onnx.json").write_bytes(b"{}")
    return voices


def _fake_piper(monkeypatch, captured):
    class Result:
        returncode = 0
        stderr = b""

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        out = pathlib.Path(cmd[cmd.index("--output_file") + 1])
        out.write_bytes(lv.pcm16_to_wav(b"\x01\x00" * 160, 22050))
        return Result()

    monkeypatch.setattr(lv.subprocess, "run", fake_run)


def test_piper_gets_utf8_env_for_devanagari(tmp_path, monkeypatch):
    voices = _voices_dir(tmp_path, ["hi_IN-rohan-medium"])
    captured = {}
    _fake_piper(monkeypatch, captured)
    engine = lv.PiperEngine(voices, binary="piper")
    wav = engine.synthesize("नमस्ते, मैं ठीक हूँ।", "hi_IN-rohan-medium")
    assert wav[:4] == b"RIFF"
    assert captured["input"].decode("utf-8").startswith("नमस्ते")
    env = captured.get("env") or {}
    assert env.get("PYTHONUTF8") == "1"
    assert env.get("PYTHONIOENCODING") == "utf-8"


def test_missing_voice_falls_back_to_sole_downloaded_rohan(
        tmp_path, monkeypatch):
    voices = _voices_dir(tmp_path, ["hi_IN-rohan-medium"])
    captured = {}
    _fake_piper(monkeypatch, captured)
    engine = lv.PiperEngine(voices, binary="piper")
    wav = engine.synthesize("Hello, I am Dot.", "en_US-lessac-medium")
    assert wav[:4] == b"RIFF"
    model_arg = captured["cmd"][captured["cmd"].index("--model") + 1]
    assert model_arg.endswith("hi_IN-rohan-medium.onnx")


def test_missing_voice_no_fallback_when_ambiguous_or_none(tmp_path):
    import pytest

    voices = _voices_dir(tmp_path, ["hi_IN-rohan-medium",
                                    "hi_IN-priyamvada-medium"])
    engine = lv.PiperEngine(voices, binary="piper")
    with pytest.raises(lv.VoiceError, match="not downloaded"):
        engine.synthesize("Hello.", "en_US-lessac-medium")

    empty = tmp_path / "empty"
    empty.mkdir()
    engine = lv.PiperEngine(empty, binary="piper")
    with pytest.raises(lv.VoiceError, match="not downloaded"):
        engine.synthesize("Hello.", "en_US-lessac-medium")
