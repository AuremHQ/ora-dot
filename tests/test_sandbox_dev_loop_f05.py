"""F0.5 (P10): sandbox dev loop precondition for the skill forge.

Acceptance before F1: a dummy skill goes fail -> output -> fix -> pass
with no human hand, inside the locked forge budget (25 model calls /
15 min / 500 MB), in an isolated folder that never touches the main
codebase, with timeout + process-tree kill, head+tail output capture
and secret masking.
"""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sandbox_dev_loop import (  # noqa: E402
    LOCKED_MAX_DISK_BYTES,
    LOCKED_MAX_MODEL_CALLS,
    LOCKED_MAX_SECONDS,
    ForgeBudget,
    SandboxDevLoop,
    mask_secrets,
)


def _loop(tmp_path, **budget_kw):
    return SandboxDevLoop(root=tmp_path / "sandboxes",
                          budget=ForgeBudget(**budget_kw))


# ---------------------------------------------------------------- budget

def test_locked_caps_are_the_forge_budget():
    b = ForgeBudget()
    assert b.max_model_calls == LOCKED_MAX_MODEL_CALLS == 25
    assert b.max_seconds == LOCKED_MAX_SECONDS == 15 * 60
    assert b.max_disk_bytes == LOCKED_MAX_DISK_BYTES == 500 * 1024 * 1024


def test_budget_cannot_be_raised_above_locked_caps():
    with pytest.raises(ValueError):
        ForgeBudget(max_model_calls=26)
    with pytest.raises(ValueError):
        ForgeBudget(max_seconds=16 * 60)
    with pytest.raises(ValueError):
        ForgeBudget(max_disk_bytes=501 * 1024 * 1024)
    with pytest.raises(ValueError):
        ForgeBudget(max_model_calls=0)


# ------------------------------------------------------- acceptance cycle

def test_dummy_skill_fail_output_fix_pass_no_human(tmp_path):
    """The F0.5 acceptance cycle: broken dummy skill, the loop feeds the
    test output to the fixer (the model-call stand-in), the fixer repairs
    it, the re-run passes. Nobody touches anything in between."""
    seen_outputs = []

    def fixer(history):
        # One model call: read the failing output, return repaired files.
        seen_outputs.append(history[-1].stdout + history[-1].stderr)
        return {"skill.py": "def add(a, b):\n    return a + b\n"}

    result = _loop(tmp_path).run(
        files={
            "skill.py": "def add(a, b):\n    return a - b\n",  # bug
            "test_skill.py": (
                "from skill import add\n\n"
                "def test_add():\n    assert add(2, 3) == 5\n"
            ),
        },
        fixer=fixer,
    )

    assert result.status == "passed"
    assert result.attempts == 2
    assert result.model_calls == 1
    assert result.history[0].exit_code != 0          # first run failed
    assert "test_add" in seen_outputs[0]             # output reached fixer
    assert result.history[1].exit_code == 0          # re-run passed
    assert "a + b" in result.final_files["skill.py"]
    assert result.elapsed_seconds < LOCKED_MAX_SECONDS


def test_passing_skill_needs_no_model_call(tmp_path):
    result = _loop(tmp_path).run(
        files={"test_ok.py": "def test_ok():\n    assert True\n"},
        fixer=lambda history: pytest.fail("fixer must not be called"),
    )
    assert result.status == "passed"
    assert result.attempts == 1
    assert result.model_calls == 0


def test_model_call_cap_stops_the_loop(tmp_path):
    calls = []

    def fixer(history):
        calls.append(1)
        return {"test_bad.py": "def test_bad():\n    assert False\n"}

    result = _loop(tmp_path, max_model_calls=2).run(
        files={"test_bad.py": "def test_bad():\n    assert False\n"},
        fixer=fixer,
    )
    assert result.status == "budget_exhausted"
    assert result.model_calls == 2 == len(calls)
    assert result.attempts == 3  # initial run + one re-run per fix


def test_no_fixer_means_one_attempt(tmp_path):
    result = _loop(tmp_path).run(
        files={"test_bad.py": "def test_bad():\n    assert False\n"})
    assert result.status == "failed"
    assert result.attempts == 1
    assert result.model_calls == 0


# ------------------------------------------------------------- isolation

def test_writes_outside_sandbox_are_rejected(tmp_path):
    sentinel = tmp_path / "main_codebase.py"
    sentinel.write_text("ORIGINAL\n")
    loop = _loop(tmp_path)
    for evil in ("../main_codebase.py", "/etc/passwd", "a/../../x.py"):
        with pytest.raises(ValueError):
            loop.run(files={evil: "pwned\n",
                            "test_ok.py": "def test_ok():\n    assert True\n"})
    assert sentinel.read_text() == "ORIGINAL\n"


def test_fixer_cannot_write_outside_sandbox_either(tmp_path):
    sentinel = tmp_path / "main_codebase.py"
    sentinel.write_text("ORIGINAL\n")
    result = _loop(tmp_path).run(
        files={"test_bad.py": "def test_bad():\n    assert False\n"},
        fixer=lambda history: {"../main_codebase.py": "pwned\n"},
    )
    assert result.status == "error"
    assert sentinel.read_text() == "ORIGINAL\n"


def test_sandbox_is_cleaned_up_by_default(tmp_path):
    result = _loop(tmp_path).run(
        files={"test_ok.py": "def test_ok():\n    assert True\n"})
    assert result.status == "passed"
    assert not Path(result.sandbox_path).exists()


# ---------------------------------------------------- timeout / tree kill

def test_timeout_kills_whole_process_tree(tmp_path):
    """A hanging test that spawned a grandchild: the timeout must kill
    the tree, not just the direct child — the grandchild's delayed
    marker file must never appear."""
    marker_code = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c',\n"
        "    'import time; time.sleep(2); open(\"grandchild.txt\",\"w\")"
        ".write(\"alive\")'])\n"
        "time.sleep(60)\n"
    )
    started = time.monotonic()
    result = _loop(tmp_path, max_seconds=1).run(
        files={"test_hang.py": "def test_hang():\n    assert True\n"},
        command=[sys.executable, "-c", marker_code],
    )
    elapsed = time.monotonic() - started
    assert result.status == "timeout"
    assert result.history[0].timed_out is True
    assert elapsed < 10  # did not wait out the 60 s sleep
    time.sleep(3)        # grandchild would have written by now if alive
    assert not list(tmp_path.rglob("grandchild.txt"))


# ------------------------------------------------------------------ disk

def test_oversized_initial_files_rejected_before_running(tmp_path):
    with pytest.raises(ValueError):
        _loop(tmp_path, max_disk_bytes=1024).run(
            files={"big.bin": "x" * 4096,
                   "test_ok.py": "def test_ok():\n    assert True\n"})


def test_disk_cap_kills_a_run_that_writes_too_much(tmp_path):
    hog = ("with open('hog.bin','wb') as f:\n"
           "    for _ in range(64):\n"
           "        f.write(b'x' * 65536)\n")  # 4 MB against a 1 MB cap
    result = _loop(tmp_path, max_disk_bytes=1024 * 1024).run(
        files={"test_ok.py": "def test_ok():\n    assert True\n"},
        command=[sys.executable, "-c", hog],
    )
    assert result.status == "disk_exceeded"


# ------------------------------------------------------- output handling

def test_output_capture_is_head_plus_tail(tmp_path):
    noisy = ("print('HEAD-MARKER')\n"
             "print('x' * 200000)\n"
             "print('TAIL-MARKER')\n")
    result = _loop(tmp_path).run(
        files={"test_ok.py": "def test_ok():\n    assert True\n"},
        command=[sys.executable, "-c", noisy],
    )
    out = result.history[0].stdout
    assert result.status == "passed"
    assert "HEAD-MARKER" in out
    assert "TAIL-MARKER" in out
    assert "truncated" in out
    assert len(out) < 20000  # bounded, not the full 200 KB


def test_secrets_masked_in_output_and_stripped_from_env(tmp_path,
                                                         monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "supersecretvalue123")
    leaky = (
        "import os\n"
        "print('env:', os.environ.get('MY_API_KEY'))\n"
        "print('token=supersecretvalue123')\n"
        "print('Authorization: Bearer abcdef1234567890')\n"
        "print('key sk-1234567890abcdefghij')\n"
    )
    result = _loop(tmp_path).run(
        files={"test_ok.py": "def test_ok():\n    assert True\n"},
        command=[sys.executable, "-c", leaky],
    )
    out = result.history[0].stdout
    assert "supersecretvalue123" not in out
    assert "abcdef1234567890" not in out
    assert "sk-1234567890abcdefghij" not in out
    assert "env: None" in out  # secret env never reached the child


def test_mask_secrets_patterns():
    text = ("password=hunter2hunter2 api_key: abcdef123456 "
            "ghp_1234567890abcdefghij AKIA1234567890ABCDEF plain text")
    masked = mask_secrets(text)
    for secret in ("hunter2hunter2", "abcdef123456",
                   "ghp_1234567890abcdefghij", "AKIA1234567890ABCDEF"):
        assert secret not in masked
    assert "plain text" in masked


def test_shell_string_command_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        _loop(tmp_path).run(
            files={"test_ok.py": "def test_ok():\n    assert True\n"},
            command="pytest -q; rm -rf /",
        )


def test_fixer_raise_is_contained_and_counted(tmp_path):
    def fixer(history):
        raise RuntimeError("model down, token=supersecretvalue123")
    result = _loop(tmp_path).run(
        files={"test_bad.py": "def test_bad():\n    assert False\n"},
        fixer=fixer)
    assert result.status == "error"
    assert result.model_calls == 1
    assert "supersecretvalue123" not in result.reason


def test_fixer_empty_fix_is_an_error_not_a_spin(tmp_path):
    result = _loop(tmp_path).run(
        files={"test_bad.py": "def test_bad():\n    assert False\n"},
        fixer=lambda history: {})
    assert result.status == "error"
    assert result.attempts == 1
