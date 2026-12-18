"""Shell V2 S2 — result envelope, fail-fast, tree-kill (fixtures
4,5,6,7,8). Fake success = sabse bada violation: exit_code hamesha
propagated native code, masked-0 kabhi nahi."""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import shell_envelope
from ora_dot.config import Settings

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX shell")
PY = sys.executable


def _settings(tmp_path):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    s = Settings(data_dir=tmp_path / "data", workdir=work)
    s.data_dir.mkdir(exist_ok=True)
    return s


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1]
        return state.split()[0] != "Z"
    except OSError:
        return True


@posix
def test_envelope_shape_ok(tmp_path):
    env = shell_envelope.run_envelope(
        _settings(tmp_path), f"{PY} -c \"print('hello')\"", shell="bash")
    assert env["ok"] is True
    assert env["exit_code"] == 0
    assert env["shell"] == "bash"
    assert "hello" in env["stdout_head"]
    assert env["error_class"] is None
    assert env["duration_ms"] >= 0
    assert env["truncated"] is False
    assert env["artifact_id"]


@posix
def test_fixture7_failing_command_structured_stderr(tmp_path):
    env = shell_envelope.run_envelope(
        _settings(tmp_path),
        f"{PY} -c \"import sys; sys.stderr.write('boom\\n'); sys.exit(3)\"",
        shell="bash")
    assert env["ok"] is False
    assert env["exit_code"] == 3          # propagated, masked-0 nahi
    assert "boom" in env["stderr"]
    assert env["error_class"] == "logic"


@posix
def test_fixture4_long_output_head_tail_truncated(tmp_path):
    env = shell_envelope.run_envelope(
        _settings(tmp_path),
        f"{PY} -c \"[print(f'line {{i}}') for i in range(12000)];"
        " print('LAST-LINE')\"",
        shell="bash")
    assert env["ok"] is True
    assert env["truncated"] is True
    assert env["stdout_head"].startswith("line 0")
    assert len(env["stdout_head"]) <= 4096
    assert "LAST-LINE" in env["stdout_tail"]
    assert len(env["stdout_tail"]) <= 12288


@posix
def test_fixture5_slow_command_timeout_deadline(tmp_path):
    t0 = time.monotonic()
    env = shell_envelope.run_envelope(
        _settings(tmp_path),
        f"{PY} -c \"import time; time.sleep(90)\"",
        shell="bash", timeout_s=2)
    elapsed = time.monotonic() - t0
    assert env["ok"] is False
    assert env["error_class"] == "timeout"
    assert 1.0 <= elapsed <= 4.0          # deadline 2s ±2s


@posix
def test_fixture6_orphan_spawner_tree_kill_zero_zombie(tmp_path):
    pid_file = tmp_path / "work" / "child.pid"
    script = (
        "import subprocess,sys,time,pathlib;"
        f"p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(90)']);"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid));"
        "time.sleep(90)")
    env = shell_envelope.run_envelope(
        _settings(tmp_path), f"{PY} -c \"{script}\"",
        shell="bash", timeout_s=2)
    assert env["error_class"] == "timeout"
    child_pid = int(pid_file.read_text())
    for _ in range(50):
        if not _alive(child_pid):
            break
        time.sleep(0.1)
    assert not _alive(child_pid)          # grandchild bhi mara


@posix
def test_fixture8_interactive_prompt_idle_no_hang(tmp_path):
    t0 = time.monotonic()
    env = shell_envelope.run_envelope(
        _settings(tmp_path),
        f"{PY} -c \"import time; print('continue? y/n', flush=True);"
        " time.sleep(90)\"",
        shell="bash", timeout_s=60, idle_timeout_s=1)
    elapsed = time.monotonic() - t0
    assert env["ok"] is False
    assert env["error_class"] == "interactive"
    assert elapsed < 10                   # hang nahi


@posix
def test_spawn_fail_fast_envelope(tmp_path):
    t0 = time.monotonic()
    env = shell_envelope.run_envelope(
        _settings(tmp_path), "no-such-program-xyz-123 --help",
        shell="bash")
    elapsed = time.monotonic() - t0
    assert env["ok"] is False
    assert env["exit_code"] not in (0, None)
    assert elapsed < 5


def test_classify_error_classes():
    c = shell_envelope.classify_error
    assert c("Access is denied. Run as administrator") == "elevation"
    assert c("running scripts is disabled on this system") == "policy-block"
    assert c("Could not resolve host: example.invalid") == "network"
    assert c("connection reset by peer") in ("network", "flaky")
    assert c("some plain failure") == "logic"


@posix
def test_retry_readonly_once_write_never(tmp_path):
    counter = tmp_path / "work" / "n.txt"
    script = (
        "import pathlib,sys;"
        f"p=pathlib.Path({str(counter)!r});"
        "n=int(p.read_text()) if p.exists() else 0;"
        "p.write_text(str(n+1));"
        "sys.stderr.write('connection reset by peer\\n');"
        "sys.exit(1 if n==0 else 0)")
    env = shell_envelope.run_envelope(
        _settings(tmp_path), f"{PY} -c \"{script}\"",
        shell="bash", read_only=True)
    assert counter.read_text() == "2"     # ek retry hua
    assert env["ok"] is True

    counter.write_text("0")
    env = shell_envelope.run_envelope(
        _settings(tmp_path), f"{PY} -c \"{script}\"",
        shell="bash", read_only=False)
    assert counter.read_text() == "1"     # write retry MANA
    assert env["ok"] is False


def test_envelope_from_existing_result_no_masked_zero():
    env = shell_envelope.envelope_from_result(
        {"ok": False, "returncode": 7, "stdout": "out", "stderr": "err",
         "shell": "powershell", "duration_s": 1.5, "truncated": False})
    assert env["ok"] is False
    assert env["exit_code"] == 7
    assert env["duration_ms"] == 1500
    assert env["error_class"] == "logic"
