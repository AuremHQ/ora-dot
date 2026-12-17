"""G7: Piper installed in the venv (pip install piper-tts) must be found
even when the venv Scripts/bin dir is not on PATH.

On the PC, Dot runs from its venv python; pip puts piper.exe next to
that python.exe, but PATH lookup alone misses it, so live TTS stayed
honest-unavailable despite Piper being installed.
"""
import pathlib
import sys
import types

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


def _venv_with_piper(tmp_path, monkeypatch, exe_name="piper.exe"):
    """PATH has no piper; piper sits only beside sys.executable."""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    piper = scripts / exe_name
    piper.write_bytes(b"fake piper")
    monkeypatch.setattr(lv.shutil, "which", lambda name: None)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    return piper


def test_piper_engine_finds_piper_beside_sys_executable(
        tmp_path, monkeypatch):
    piper = _venv_with_piper(tmp_path, monkeypatch)
    engine = lv.PiperEngine(tmp_path / "voices")
    assert engine.binary == str(piper)
    assert engine.describe["installed"] is True


def test_piper_engine_finds_bare_piper_beside_sys_executable(
        tmp_path, monkeypatch):
    piper = _venv_with_piper(tmp_path, monkeypatch, exe_name="piper")
    engine = lv.PiperEngine(tmp_path / "voices")
    assert engine.binary == str(piper)


def test_detect_and_registry_use_venv_piper(tmp_path, monkeypatch):
    """Chain: detection + registry must agree, else live stays off."""
    piper = _venv_with_piper(tmp_path, monkeypatch)
    voices = tmp_path / "voices"
    voices.mkdir()
    (voices / "hi_IN-rohan-medium.onnx").write_bytes(b"x")
    (voices / "hi_IN-rohan-medium.onnx.json").write_text("{}")
    status = lv.detect_engines(tmp_path)
    assert status["tts"]["binary"] is True
    assert status["tts"]["installed"] is True
    registry = lv.EngineRegistry(tmp_path)
    assert isinstance(registry.tts, lv.PiperEngine)
    assert registry.tts.binary == str(piper)


def test_path_piper_still_wins_and_missing_stays_honest(
        tmp_path, monkeypatch):
    _venv_with_piper(tmp_path, monkeypatch)
    monkeypatch.setattr(lv.shutil, "which",
                        lambda name: "/usr/bin/piper")
    assert lv.PiperEngine(tmp_path / "voices").binary == "/usr/bin/piper"

    empty = tmp_path / "empty" / "bin"
    empty.mkdir(parents=True)
    monkeypatch.setattr(lv.shutil, "which", lambda name: None)
    monkeypatch.setattr(sys, "executable", str(empty / "python"))
    engine = lv.PiperEngine(tmp_path / "voices")
    assert engine.binary == ""
    assert engine.describe["installed"] is False
