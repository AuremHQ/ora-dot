"""CI runs `pytest -q` from the repo root with no PYTHONPATH. Test files under
backend/tests import `ora_dot` at module level, so collection must work with
backend/ on sys.path via the root conftest (7 files errored before)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = [
    "backend/tests/test_mission_allowlist_f15.py",
    "backend/tests/test_mission_auto_detect_dec18.py",
    "backend/tests/test_file_truth_chain_dec18.py",
]


def _env():
    import os
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return env


def test_backend_tests_collect_without_pythonpath():
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q",
         "-p", "no:cacheprovider", *FILES],
        cwd=ROOT, env=_env(), capture_output=True, text=True, timeout=300,
        check=False)
    assert "No module named 'ora_dot'" not in r.stdout + r.stderr
    assert r.returncode == 0, r.stdout[-800:]


def test_conftest_adds_backend_once_and_first():
    import conftest as root_conftest  # noqa: F401  (root conftest module)
    backend = str(ROOT / "backend")
    assert sys.path.count(backend) == 1
