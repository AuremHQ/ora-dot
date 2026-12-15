"""No console window: every subprocess Dot spawns on Windows must hide
its console (CREATE_NO_WINDOW). The live Dot server has no console of
its own (MainWindowHandle=0), so a console-subsystem child without the
flag gets a NEW VISIBLE console window on the user's desktop — the
cmd popup Teji reported (2026-11-29): every approved shell command
popped a cmd terminal.

Tests are mock-based so they run on Linux CI too: they simulate
Windows by setting subprocess.CREATE_NO_WINDOW to its real Windows
value (0x08000000) and assert the flag is passed through. A second
test asserts the Linux fallback (no attribute -> creationflags 0,
no crash)."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import autopilot, media, notifications, plugin_loader, windows_scheduler
from ora_dot.browser import BrowserWorker
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.local_voice import PiperEngine, WhisperCppEngine
from ora_dot.mcp_client import StdioMCPClient
from ora_dot.tools import run_tool

# The real CREATE_NO_WINDOW value on Windows (0x08000000).
NO_WINDOW = 0x08000000


@pytest.fixture
def windows_flag(monkeypatch):
    """Pretend to be Windows: CREATE_NO_WINDOW exists with its real
    value, so the production getattr() picks it up."""
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", NO_WINDOW,
                        raising=False)
    return NO_WINDOW


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _ok_run(stdout="", stderr=""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0)


class _FakePopen:
    """Stands in for Popen (Shell v2 streams through pipes): yields
    ``out`` once on stdout, exits 0."""

    last_kwargs: ClassVar[dict] = {}

    def __init__(self, argv, **kwargs):
        import io
        type(self).last_kwargs = kwargs
        self.pid = 4242
        self.returncode = 0
        self.stdout = io.BytesIO(_FakePopen.out)
        self.stderr = io.BytesIO(b"")

    out = b"hi\n"

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_shell_passes_no_window_flag(tmp_path, windows_flag, monkeypatch):
    """The reported bug: an approved shell command popped a cmd
    window. _shell must pass CREATE_NO_WINDOW — and output must
    still come back to chat through the captured pipes."""
    db, settings = _setup(tmp_path)
    monkeypatch.setattr("ora_dot.shell_run._NO_WINDOW", NO_WINDOW)
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    r = run_tool(db, settings, "shell", {"command": "echo hi"})
    assert r["ok"] is True
    assert r["output"].strip() == "hi"
    assert _FakePopen.last_kwargs["creationflags"] == NO_WINDOW
    assert _FakePopen.last_kwargs["stdout"] == subprocess.PIPE


def test_shell_falls_back_without_flag(tmp_path, monkeypatch):
    """On Linux CREATE_NO_WINDOW does not exist — the code must not
    crash and must still pass creationflags (0, ignored there)."""
    monkeypatch.delattr(subprocess, "CREATE_NO_WINDOW", raising=False)
    monkeypatch.setattr("ora_dot.shell_run._NO_WINDOW", 0)
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    r = run_tool(db, settings, "shell", {"command": "echo hi"})
    assert r["ok"] is True
    assert _FakePopen.last_kwargs["creationflags"] == 0


def test_gpu_info_passes_no_window_flag(tmp_path, windows_flag):
    """nvidia-smi is a console program; the background hardware
    probe must not flash a window either."""
    with (mock.patch("ora_dot.autopilot.shutil.which",
                     return_value="/usr/bin/nvidia-smi"),
          mock.patch("subprocess.run", return_value=_ok_run(
              "GeForce RTX 5060, 8188\n")) as run):
        info = autopilot._gpu_info()
    assert info is not None
    assert info["name"] == "GeForce RTX 5060"
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW


def test_browser_worker_start_passes_no_window_flag(tmp_path, windows_flag):
    """The browser worker is a long-lived background process — without
    the flag its console window would sit on the desktop the whole
    time Dot runs."""
    _, settings = _setup(tmp_path)
    worker = BrowserWorker(settings)
    proc = mock.MagicMock()
    proc.poll.return_value = None
    with (mock.patch("subprocess.Popen", return_value=proc) as popen,
          mock.patch.object(
              BrowserWorker, "_send_locked",
              return_value={"ok": True, "headed": False})):
        worker.start()
    assert popen.call_args.kwargs["creationflags"] == NO_WINDOW


def test_whisper_transcribe_passes_no_window_flag(tmp_path, windows_flag):
    """The whisper.cpp binary must not flash a console while
    transcribing."""
    engine = WhisperCppEngine(binary="/usr/bin/whisper-cli",
                              model_path="/tmp/model.bin")

    def fake_run(cmd, **kwargs):
        out = cmd[cmd.index("--output-file") + 1]
        Path(out + ".txt").write_text("hello world")
        return _ok_run()

    with mock.patch("subprocess.run", side_effect=fake_run) as run:
        r = engine.transcribe(b"\x00\x00" * 100, None)
    assert r["text"] == "hello world"
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW


def test_piper_synthesize_passes_no_window_flag(tmp_path, windows_flag):
    """The Piper binary must not flash a console while speaking."""
    voices = tmp_path / "voices"
    voices.mkdir()
    (voices / "test-voice.onnx").write_bytes(b"fake-model")
    (voices / "test-voice.onnx.json").write_text("{}")
    engine = PiperEngine(voices, binary="/usr/bin/piper")

    def fake_run(cmd, **kwargs):
        out = cmd[cmd.index("--output_file") + 1]
        Path(out).write_bytes(b"RIFFfake-wav")
        return SimpleNamespace(stdout=b"", stderr=b"", returncode=0)

    with mock.patch("subprocess.run", side_effect=fake_run) as run:
        data = engine.synthesize("hello", "test-voice")
    assert data == b"RIFFfake-wav"
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW


def test_mcp_stdio_client_passes_no_window_flag(windows_flag):
    """An MCP server is a long-lived background process — its
    console must stay hidden too."""
    proc = mock.MagicMock()
    proc.poll.return_value = None
    with mock.patch("subprocess.Popen", return_value=proc) as popen:
        client = StdioMCPClient(["node", "server.js"])
        try:
            assert popen.call_args.kwargs["creationflags"] == NO_WINDOW
        finally:
            client.close()


def test_media_run_passes_no_window_flag(windows_flag):
    """ffmpeg runs behind the scenes — no console flash."""
    with mock.patch("subprocess.run",
                    return_value=_ok_run()) as run:
        rc, _ = media._run(["ffmpeg", "-version"])
    assert rc == 0
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW


def test_windows_toast_passes_no_window_flag(monkeypatch, windows_flag):
    """A toast must not flash a PowerShell window on the desktop.
    NOTE: faking os.name globally breaks pathlib on Linux (Path
    dispatches on os.name), so only the module's own `os` reference
    is stubbed — the real os stays posix for pathlib/tempfile."""
    monkeypatch.setattr(notifications, "os", SimpleNamespace(name="nt"))
    seen = {}

    def fake_runner(cmd, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0)

    r = notifications.send_windows_toast("Title", "Body", runner=fake_runner)
    assert r["ok"] is True
    assert seen["creationflags"] == NO_WINDOW


def test_skill_scan_passes_no_window_flag(tmp_path, windows_flag):
    """The SkillSpector scanner binary must not flash a console
    while a skill loads."""
    source = tmp_path / "skill.md"
    source.write_text("# test skill")
    with mock.patch("subprocess.run",
                    return_value=_ok_run()) as run:
        plugin_loader.scan_skill(source, tmp_path / "report.json",
                                 binary="/bin/echo")
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW


def test_scheduler_powershell_passes_no_window_flag(windows_flag):
    """Scheduled-task setup runs PowerShell behind the scenes —
    never as a window on the desktop."""
    with mock.patch("subprocess.run",
                    return_value=_ok_run("ok")) as run:
        r = windows_scheduler._powershell("Get-Date")
    assert r["ok"] is True
    assert run.call_args.kwargs["creationflags"] == NO_WINDOW
