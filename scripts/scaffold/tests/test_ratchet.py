"""T1 red-first tests for tools/ci/ratchet.py (ratchet gate)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ratchet

SCRIPT = Path(__file__).resolve().parents[1] / "ratchet.py"


def test_equal_to_baseline_passes(tmp_path):
    (tmp_path / "x.txt").write_text("5\n")
    ok, _ = ratchet.check_count("x", 5, tmp_path)
    assert ok


def test_below_baseline_passes_and_asks_to_lower(tmp_path):
    (tmp_path / "x.txt").write_text("5\n")
    ok, msg = ratchet.check_count("x", 3, tmp_path)
    assert ok and "lower" in msg.lower()


def test_above_baseline_fails(tmp_path):
    (tmp_path / "x.txt").write_text("5\n")
    ok, msg = ratchet.check_count("x", 6, tmp_path)
    assert not ok and "6" in msg and "5" in msg


@pytest.mark.parametrize("bad", ["", "abc", "-1", "1.5"])
def test_bad_baseline_content_fails_closed(tmp_path, bad):
    (tmp_path / "x.txt").write_text(bad)
    ok, _ = ratchet.check_count("x", 0, tmp_path)
    assert not ok


def test_missing_baseline_fails_closed(tmp_path):
    ok, msg = ratchet.check_count("nope", 0, tmp_path)
    assert not ok and "missing" in msg.lower()


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "a b"])
def test_baseline_name_traversal_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        ratchet.check_count(name, 0, tmp_path)


def test_count_lines_matching():
    out = "a.py:1:1: F401 x\nb.py:2:2: E741 y\nFound 2 errors.\n"
    assert ratchet.count_ruff(out) == 2
    assert ratchet.count_ruff("") == 0
    assert ratchet.count_ruff("All checks passed!\n") == 0


def test_count_mypy_only_error_lines():
    out = "a.py:1: error: bad  [x]\na.py:1: note: see\nFound 1 error in 1 file\n"
    assert ratchet.count_mypy(out) == 1


def test_count_bandit_json():
    data = json.dumps({"results": [{"test_id": "B1"}, {"test_id": "B2"}]})
    assert ratchet.count_bandit(data) == 2
    assert ratchet.count_bandit(json.dumps({"results": []})) == 0
    with pytest.raises(ValueError):
        ratchet.count_bandit("not json")


def test_audit_new_ids_fail_known_ids_pass(tmp_path):
    (tmp_path / "pip-audit-known.txt").write_text("# known\nPYSEC-1\nPYSEC-2\n")
    audit = json.dumps({"dependencies": [
        {"name": "p", "version": "1", "vulns": [{"id": "PYSEC-1"}]}]})
    ok, _ = ratchet.check_audit(audit, tmp_path)
    assert ok
    audit2 = json.dumps({"dependencies": [
        {"name": "p", "version": "1", "vulns": [{"id": "PYSEC-9"}]}]})
    ok2, msg = ratchet.check_audit(audit2, tmp_path)
    assert not ok2 and "PYSEC-9" in msg


def test_audit_malformed_input_fails_closed(tmp_path):
    (tmp_path / "pip-audit-known.txt").write_text("")
    ok, _ = ratchet.check_audit("garbage", tmp_path)
    assert not ok


def test_cli_exit_codes(tmp_path):
    (tmp_path / "x.txt").write_text("1\n")
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), "count", "x", "2",
                        "--dir", str(tmp_path)], capture_output=True, text=True, check=False)
    assert r.returncode == 1
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), "count", "x", "1",
                        "--dir", str(tmp_path)], capture_output=True, text=True, check=False)
    assert r.returncode == 0


@pytest.mark.parametrize("line,expected", [
    ("54 failed, 1753 passed, 75 skipped, 8 warnings, 1879 errors in 86.43s (0:01:26)", 1933),
    ("3 passed in 0.1s", 0),
    ("1 failed, 2 passed in 1s", 1),
    ("2 errors in 1s", 2),
    ("1 error in 1s", 1),
])
def test_count_pytest_failed_plus_errors(line, expected):
    assert ratchet.count_pytest("noise\n" + line + "\n") == expected


def test_count_pytest_no_summary_line_fails_closed():
    with pytest.raises(ValueError):
        ratchet.count_pytest("collected nothing, crashed")


def test_ruff_isolated_recount_ignores_per_file_ignores(tmp_path):
    # ruff.toml freezes F401 in a.py so plain ruff passes; the recount
    # must still see the finding, and a second one must raise the count.
    if ratchet.shutil.which("ruff") is None:
        pytest.skip("ruff not installed")
    (tmp_path / "ruff.toml").write_text(
        '[lint.per-file-ignores]\n"a.py" = ["F401"]\n')
    (tmp_path / "a.py").write_text("import os\n")
    assert ratchet.count_ruff_isolated(tmp_path) == 1
    (tmp_path / "a.py").write_text("import os\nimport sys\n")
    assert ratchet.count_ruff_isolated(tmp_path) == 2


def test_ruff_isolated_recount_missing_binary_fails_closed(monkeypatch, tmp_path):
    # No ruff on PATH and no repo .venv ruff either: fail closed.
    monkeypatch.setattr(ratchet.shutil, "which", lambda _: None)
    with pytest.raises(ValueError):
        ratchet.count_ruff_isolated(tmp_path)


def test_ruff_isolated_recount_falls_back_to_repo_venv(tmp_path, monkeypatch):
    # CI backend job installs ruff only into .venv (not on PATH) and
    # invokes .venv/bin/ruff; the recount must find that same binary
    # instead of failing with "ruff binary not found on PATH", which
    # killed the backend job before pytest ever ran.
    if sys.platform == "win32":
        pytest.skip("fake ruff is a POSIX shell script")
    monkeypatch.setattr(ratchet.shutil, "which", lambda _: None)
    bindir = tmp_path / ".venv" / "bin"
    bindir.mkdir(parents=True)
    fake = bindir / "ruff"
    fake.write_text("#!/bin/sh\necho 'a.py:1:1: F401 unused'\nexit 1\n")
    fake.chmod(0o755)
    assert ratchet.count_ruff_isolated(tmp_path) == 1
