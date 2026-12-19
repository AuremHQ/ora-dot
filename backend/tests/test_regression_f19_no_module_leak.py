"""Scan F-19: a test file must not leave stub modules or patched
attributes behind in ``sys.modules``.

``test_autonomy_unify_dec18.py`` used to insert fake ``ora_dot.*``
modules at import time and set ``Database = object`` / ``log_event =
lambda`` on them, never restoring. In a full run (how CI runs it) that
poisoned ~600 unrelated tests (``TypeError: object() takes no
arguments``). It passed alone, so nobody saw it.

These tests run that file in a CLEAN child interpreter (collection plus
execution, like a real run) and then check the real modules are intact.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "backend" / "tests" / "test_autonomy_unify_dec18.py"

CHILD = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[3])   # backend/ (python -I ignores env)
    import pytest

    target = sys.argv[1]
    mode = sys.argv[2]            # "collect" or "run"
    args = ["-q", "--no-header", "-p", "no:cacheprovider", target]
    if mode == "collect":
        args.insert(0, "--collect-only")
    code = pytest.main(args)

    import ora_dot.database as database
    import ora_dot.audit as audit
    import ora_dot.profile as profile
    import ora_dot.gates as gates

    problems = []
    if database.Database is object:
        problems.append("database.Database was replaced by object")
    if getattr(audit.log_event, "__module__", "") != "ora_dot.audit":
        problems.append("audit.log_event was replaced")
    if getattr(audit.now_iso, "__module__", "") != "ora_dot.audit":
        problems.append("audit.now_iso was replaced")
    if getattr(profile.get_preference, "__module__", "") \\
            != "ora_dot.profile":
        problems.append("profile.get_preference was replaced")
    if not hasattr(gates, "auto_run_allowed"):
        problems.append("gates is not the real module")
    print("PYTEST_EXIT", int(code))
    print("PROBLEMS", problems)
    sys.exit(1 if problems else 0)
""")


def _run_child(mode):
    return subprocess.run(
        [sys.executable, "-I", "-c", CHILD, str(TARGET), mode,
         str(ROOT / "backend")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
        env={"PATH": "/usr/bin:/bin", "HOME": str(ROOT)},
        check=False)


def test_collecting_the_autonomy_file_leaves_real_modules_intact():
    done = _run_child("collect")
    assert done.returncode == 0, done.stdout + done.stderr


def test_running_the_autonomy_file_leaves_real_modules_intact():
    done = _run_child("run")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PYTEST_EXIT 0" in done.stdout  # its own tests still pass
