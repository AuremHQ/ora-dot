"""G7 Jarvis: Rohan default + live engine registry wiring."""
import sys
import types
from typing import ClassVar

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
import pathlib

pkg = types.ModuleType("ora_dot")
pkg.__path__ = [str(pathlib.Path(__file__).resolve().parents[1]
                    / "backend" / "ora_dot")]
sys.modules.setdefault("ora_dot", pkg)

from ora_dot import local_voice as lv


def test_hindi_default_is_rohan():
    assert lv.REPLY_TO_PIPER_VOICE["hi"] == "hi_IN-rohan-medium"
    assert lv.REPLY_TO_PIPER_VOICE["hinglish"] == "hi_IN-rohan-medium"
    assert lv.resolve_tts_voice("hi") == "hi_IN-rohan-medium"


class FakeStt:
    describe: ClassVar[dict] = {"engine": "faster-whisper", "installed": True}

    def transcribe(self, pcm, language):
        return {"text": "namaste", "language": language}


class FakeTts:
    describe: ClassVar[dict] = {"engine": "piper", "installed": True}

    def synthesize(self, text, voice_id):
        self.voice_id = voice_id
        return lv.pcm16_to_wav(b"\x01\x00" * 160)


def test_live_adapters_bridge_protocols():
    stt = lv.LiveSttAdapter(FakeStt())
    assert stt.transcribe(b"\x00\x00", 16000, "hi-IN") == "namaste"
    tts = lv.LiveTtsAdapter(FakeTts())
    chunks = list(tts.synthesize("hello", "", "hinglish"))
    assert b"".join(chunks) == b"\x01\x00" * 160


def test_wire_live_engines_registers_only_when_installed(tmp_path):
    registered = {}
    reg = lv.EngineRegistry.__new__(lv.EngineRegistry)
    reg.data_dir = tmp_path
    reg.stt, reg.tts = FakeStt(), FakeTts()
    ok = lv.wire_live_engines(
        tmp_path, registry=reg,
        register=lambda s, t: registered.update(stt=s, tts=t))
    assert ok is True
    assert isinstance(registered["stt"], lv.LiveSttAdapter)
    assert isinstance(registered["tts"], lv.LiveTtsAdapter)

    reg.stt = lv.UnavailableEngine("stt", "no", "hint")
    assert lv.wire_live_engines(
        tmp_path, registry=reg,
        register=lambda s, t: registered.update(bad=True)) is False
    assert "bad" not in registered
