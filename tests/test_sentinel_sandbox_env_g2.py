"""G2 live proof 2026-12-18 (job d1f5ece483e3e808): sandbox
tests died at setup under Dot's env (no TEMP/TMP/HOME, cwd
System32) while passing from a shell. _run_test must give the
sandbox its own temp/home, keep the output tail (root error is
at the end), and setup/collection errors must read as infra,
not RED/GREEN verdicts."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel_fix import SentinelFixer, _test_infra_error


def _fixer(tmp_path):
    return SentinelFixer(tmp_path / "data", tmp_path)


def test_run_test_sets_sandbox_temp_env(tmp_path):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    res = _fixer(tmp_path)._run_test(sandbox, [
        sys.executable, "-c",
        ("import os; print(os.environ.get('TEMP')); "
         "print(os.environ.get('TMP')); "
         "print(os.environ.get('USERPROFILE'))")])
    assert res["exit_code"] == 0
    lines = res["output"].strip().splitlines()
    assert lines == [str(sandbox / ".sentinel-tmp")] * 3
    assert (sandbox / ".sentinel-tmp").is_dir()


def test_run_test_keeps_output_tail(tmp_path):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    res = _fixer(tmp_path)._run_test(sandbox, [
        sys.executable, "-c",
        "print('x' * 5000); print('ROOT-ERROR-MARKER')"])
    assert "ROOT-ERROR-MARKER" in res["output"]
    assert len(res["output"]) <= 2000


def test_setup_error_is_infra_not_verdict():
    assert _test_infra_error(
        {"output": "ERROR at setup of test_x"})
    assert _test_infra_error(
        {"output": "ERROR collecting tests/test_x.py"})
    assert not _test_infra_error(
        {"output": "FAILED tests/test_x.py::test_x - assert 1 == 2"})
    assert not _test_infra_error({"output": "1 passed"})
