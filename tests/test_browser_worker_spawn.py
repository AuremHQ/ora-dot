"""Browser worker spawn hardening (Dec 15 2026).

Root cause of the "inspect.py shadow" crash: the worker was spawned
with cwd = the user's home and ``python -m``, so any stray ``inspect.py``
there shadowed the stdlib and the worker died at import. Dot then
waited the whole start timeout for a reply that never came.

Fix under test: (1) never spawn from the user's workdir, (2) Python's
safe-path mode (-P / PYTHONSAFEPATH), (3) a worker that dies before
answering fails fast with its real error, not a blank wait.
"""
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser
from ora_dot.config import Settings

BACKEND = str(Path(browser.__file__).resolve().parent.parent)


def _settings(tmp_path, workdir=None):
    return Settings(data_dir=tmp_path / "data", workdir=workdir or tmp_path / "home")


def test_launch_never_uses_the_users_workdir(tmp_path):
    s = _settings(tmp_path)
    _argv, _env, cwd = browser.worker_launch(s, BACKEND)
    assert Path(cwd) != Path(s.workdir)
    assert Path(cwd) == Path(s.data_dir)


def test_launch_sets_safe_path_flags(tmp_path):
    argv, env, _cwd = browser.worker_launch(_settings(tmp_path), BACKEND)
    assert env["PYTHONSAFEPATH"] == "1"
    assert argv[-2:] == ["-m", "ora_dot.browser_worker"]
    assert "-P" in argv
    assert BACKEND in env["PYTHONPATH"].split(browser.os.pathsep)


def test_shadow_inspect_in_home_cannot_hijack_the_worker(tmp_path):
    """Regression: a fake inspect.py in the user's folder must not be imported."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "inspect.py").write_text("raise RuntimeError('SHADOWED')\n")
    s = _settings(tmp_path, workdir=home)
    s.data_dir.mkdir(parents=True)
    argv, env, cwd = browser.worker_launch(s, BACKEND)
    # Same interpreter flags, env and cwd as the real spawn; only the
    # entry point is swapped for a probe that imports the stdlib module.
    probe = argv[:-2] + ["-c", "import inspect, ora_dot; print(inspect.__file__)"]
    out = subprocess.run(probe, env=env, cwd=cwd, capture_output=True,
                         text=True, timeout=30, check=False)
    assert out.returncode == 0, out.stderr
    assert str(home) not in out.stdout


def test_old_style_spawn_is_hijacked_by_the_shadow(tmp_path):
    """Non-vacuity: the OLD spawn (cwd=home, no -P) really is broken."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "inspect.py").write_text("raise RuntimeError('SHADOWED')\n")
    probe = subprocess.run(
        [sys.executable, "-m", "ora_dot.browser_worker"], cwd=home,
        input="", capture_output=True, text=True, timeout=30, check=False,
        env={**browser.os.environ, "PYTHONPATH": BACKEND})
    assert "SHADOWED" in probe.stderr


def test_worker_that_dies_at_start_fails_fast_with_real_error(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(browser, "_WORKER_START_TIMEOUT", 20)
    crash = [sys.executable, "-c",
             "import sys; print('boom: the real error', file=sys.stderr); sys.exit(3)"]
    monkeypatch.setattr(
        browser, "worker_launch",
        lambda settings, backend_dir: (crash, dict(browser.os.environ), str(settings.data_dir)))
    w = browser.BrowserWorker(s)
    t0 = time.monotonic()
    with pytest.raises(browser.BrowserError) as ei:
        w.start()
    assert time.monotonic() - t0 < 5, "must fail fast, not wait the start timeout"
    assert "boom: the real error" in str(ei.value)
    assert not w.running


def test_crash_message_is_bounded_and_single_line(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(browser, "_WORKER_START_TIMEOUT", 20)
    crash = [sys.executable, "-c",
             "import sys\nfor i in range(500): print('line', i, 'x'*50, file=sys.stderr)\nsys.exit(1)"]
    monkeypatch.setattr(
        browser, "worker_launch",
        lambda settings, backend_dir: (crash, dict(browser.os.environ), str(settings.data_dir)))
    with pytest.raises(browser.BrowserError) as ei:
        browser.BrowserWorker(s).start()
    msg = str(ei.value)
    assert "\n" not in msg and len(msg) < 700
    assert "line 499" in msg  # the END of the log, where the real error is
