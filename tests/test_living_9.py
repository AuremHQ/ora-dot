"""Phase 9 — living system: a truthful "what is running", a kill switch
that really stops everything, no orphan processes, a worker crash that
says so fast, READ retried once and WRITE never retried, and one
browser task at a time."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser, browser_agent, living, shell_run, takeover
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.runs import RunRegistry

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX processes")

STUB = r'''
import json, os, subprocess, sys, time
d = os.environ["STUB_DIR"]
def log(cmd):
    with open(os.path.join(d, "cmds.log"), "a") as f:
        f.write(cmd + "\n")
for line in sys.stdin:
    msg = json.loads(line)
    cmd = msg.get("cmd")
    log(cmd)
    if cmd == "start":
        child = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(120)"])
        open(os.path.join(d, "grandchild.pid"), "w").write(str(child.pid))
        print(json.dumps({"ok": True, "headed": False,
                          "engine": "chromium"}), flush=True)
        continue
    marker = os.path.join(d, "crash_" + str(cmd))
    if os.path.exists(marker):
        if not os.path.exists(marker + ".keep"):
            os.remove(marker)
        sys.stderr.write("Fatal: stub crashed on " + str(cmd) + "\n")
        sys.exit(1)
    print(json.dumps({"ok": True, "text": "hello"}), flush=True)
'''


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1]
        return state.split()[0] != "Z"
    except OSError:
        return True


@pytest.fixture
def stub(tmp_path, monkeypatch):
    d = tmp_path / "stub"
    d.mkdir()
    script = d / "stub_worker.py"
    script.write_text(STUB)
    env = dict(os.environ, STUB_DIR=str(d))
    monkeypatch.setattr(
        browser, "worker_launch",
        lambda settings, backend_dir: ([sys.executable, str(script)],
                                       env, str(d)))
    settings = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    settings.data_dir.mkdir()
    w = browser.BrowserWorker(settings, "main")
    yield w, d
    w.stop()
    pid_file = d / "grandchild.pid"
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text()), 9)
        except OSError:
            pass


def _cmds(d):
    p = d / "cmds.log"
    return p.read_text().split() if p.exists() else []


# ---- worker crash: a real error, fast -------------------------------------

@posix
def test_worker_crash_gives_the_real_error_within_5_seconds(stub):
    w, d = stub
    (d / "crash_click").write_text("")
    (d / "crash_click.keep").write_text("")
    t0 = time.monotonic()
    with pytest.raises(browser.BrowserError) as e:
        w.send({"cmd": "click", "selector": "#x"})
    assert time.monotonic() - t0 < 5
    assert "crashed" in str(e.value)
    assert "stub crashed on click" in str(e.value)   # the real error


# ---- READ retried once, WRITE never ------------------------------------------

@posix
def test_read_is_retried_once_after_a_crash(stub):
    w, d = stub
    w.start()
    (d / "crash_read").write_text("")        # crashes once, then works
    r = w.send({"cmd": "read"})
    assert r["ok"] and r["text"] == "hello"
    assert _cmds(d).count("read") == 2       # tried, restarted, tried
    assert _cmds(d).count("start") == 2


@posix
def test_read_that_keeps_crashing_is_retried_only_once(stub):
    w, d = stub
    w.start()
    (d / "crash_read").write_text("")
    (d / "crash_read.keep").write_text("")   # crashes every time
    with pytest.raises(browser.BrowserError):
        w.send({"cmd": "read"})
    assert _cmds(d).count("read") == 2       # not 3, not a loop


@posix
def test_write_is_never_retried_and_the_error_says_it_may_have_applied(stub):
    w, d = stub
    w.start()
    (d / "crash_click").write_text("")       # would work on a retry
    with pytest.raises(browser.BrowserError) as e:
        w.send({"cmd": "click", "selector": "#buy"})
    assert _cmds(d).count("click") == 1      # exactly once
    msg = str(e.value).lower()
    assert "not retried" in msg and "may" in msg


@posix
@pytest.mark.parametrize("cmd", ["click", "fill", "download"])
def test_every_write_command_is_in_the_no_retry_set(cmd):
    assert cmd in browser.WRITE_CMDS
    assert cmd not in browser.READ_CMDS


# ---- no orphans -------------------------------------------------------------------

@posix
def test_stopping_the_worker_kills_its_children_too(stub):
    w, d = stub
    w.start()
    pid = int((d / "grandchild.pid").read_text())
    assert _alive(pid)
    w.stop()
    time.sleep(0.4)
    assert not _alive(pid)


@posix
def test_restart_after_crash_leaves_no_orphan_from_the_old_worker(stub):
    w, d = stub
    w.start()
    old = int((d / "grandchild.pid").read_text())
    (d / "crash_read").write_text("")
    w.send({"cmd": "read"})                  # crash -> restart -> retry
    time.sleep(0.4)
    assert not _alive(old)


# ---- state machine ---------------------------------------------------------------------

def test_derive_state_covers_every_state():
    d = living.derive_state
    assert d(running=0, verifying=0, commands=0, held=False) == "IDLE"
    assert d(running=1, verifying=0, commands=0, held=False) == "RUNNING"
    assert d(running=0, verifying=0, commands=1, held=False) == "RUNNING"
    assert d(running=1, verifying=1, commands=0, held=False) == "VERIFYING"
    assert d(running=1, verifying=0, commands=0, held=True) == "HELD"
    assert d(running=0, verifying=0, commands=0, held=True) == "HELD"


def test_transitions_are_validated():
    assert living.can_transition("IDLE", "RUNNING")
    assert living.can_transition("RUNNING", "VERIFYING")
    assert living.can_transition("VERIFYING", "DONE")
    assert living.can_transition("RUNNING", "HELD")
    assert living.can_transition("HELD", "RUNNING")
    assert living.can_transition("RUNNING", "STOPPED")
    assert not living.can_transition("IDLE", "DONE")
    assert not living.can_transition("DONE", "VERIFYING")
    assert not living.can_transition("STOPPED", "VERIFYING")
    assert not living.can_transition("NOPE", "IDLE")


def test_last_outcome_is_remembered_until_the_next_task():
    m = living.Machine()
    assert m.state == "IDLE"
    m.go("RUNNING")
    m.go("VERIFYING")
    m.go("DONE")
    assert m.state == "DONE"
    m.go("RUNNING")                           # a new task begins
    assert m.state == "RUNNING"
    with pytest.raises(ValueError):
        m.go("DONE")                          # skipped verifying


# ---- truthful "what is running" -------------------------------------------------------------

def _app_parts(tmp_path):
    settings = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    settings.data_dir.mkdir(exist_ok=True)
    return settings, RunRegistry()


def test_status_idle_says_nothing_is_running(tmp_path):
    settings, reg = _app_parts(tmp_path)
    st = living.status(settings, reg)
    assert st["state"] == "IDLE"
    assert st["running"] == [] and st["shell"] == 0
    assert "nothing" in st["summary"].lower()


def test_status_names_the_running_chat_and_command(tmp_path):
    settings, reg = _app_parts(tmp_path)

    async def go():
        run = reg.create("scan my repo", None, None, "user")

        async def work():
            run.status = "running"
            run.set_stage("generating")
            await asyncio.sleep(5)
        reg.start(run, work())
        await asyncio.sleep(0.05)
        st = living.status(settings, reg)
        run.task.cancel()
        return st
    st = asyncio.run(go())
    assert st["state"] == "RUNNING"
    assert st["running"][0]["stage"] == "generating"
    assert "scan my repo" in st["summary"]


def test_status_reports_a_hold_honestly(tmp_path):
    settings, reg = _app_parts(tmp_path)
    takeover.hold(settings, "main", kind="login",
                  evidence="Sign in", url="https://x.test/login",
                  title="Sign in", labels=[])
    try:
        st = living.status(settings, reg)
        assert st["state"] == "HELD"
        assert "login" in st["summary"].lower()
    finally:
        takeover.release_now(settings, "main")


def test_a_finished_run_is_not_reported_as_running(tmp_path):
    settings, reg = _app_parts(tmp_path)
    run = reg.create("hi", None, None, "user")
    run.status = "done"
    assert living.status(settings, reg)["state"] == "IDLE"


# ---- kill switch -----------------------------------------------------------------------------

@posix
def test_kill_switch_stops_runs_commands_browser_and_hold(tmp_path,
                                                          monkeypatch):
    settings, reg = _app_parts(tmp_path)
    closed = []
    monkeypatch.setattr(browser, "close_worker",
                        lambda bot_id=None: closed.append(bot_id))
    takeover.hold(settings, "main", kind="captcha", evidence="verify",
                  url="https://x.test", title="t", labels=[])

    async def go():
        run = reg.create("long task", None, None, "user")

        async def work():
            run.status = "running"
            await asyncio.sleep(30)
        reg.start(run, work())
        await asyncio.sleep(0.05)
        import threading
        box = {}
        th = threading.Thread(target=lambda: box.update(
            r=shell_run.run(settings, "sleep 30", run_id="k1")))
        th.start()
        await asyncio.sleep(0.5)
        out = living.kill_switch(settings, reg)
        th.join(10)
        await asyncio.sleep(0.05)
        return run, out, box
    _run, out, box = asyncio.run(go())
    assert out["runs_stopped"] == 1
    assert out["commands_stopped"] == 1
    assert out["browser_closed"] is True and closed == [None]
    assert out["hold_released"] is True
    assert takeover.status(settings, "main")["held"] is False
    assert box["r"].get("cancelled") is True
    assert shell_run.running_count() == 0
    assert living.status(settings, reg)["state"] != "RUNNING"


def test_kill_switch_when_nothing_runs_is_a_clean_no_op(tmp_path,
                                                        monkeypatch):
    settings, reg = _app_parts(tmp_path)
    monkeypatch.setattr(browser, "close_worker", lambda bot_id=None: None)
    out = living.kill_switch(settings, reg)
    assert out["ok"] is True
    assert out["runs_stopped"] == 0 and out["commands_stopped"] == 0


# ---- one task at a time -----------------------------------------------------------------------

def test_second_browser_task_is_refused_while_one_is_live(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app
    app = create_app()
    app.state.db = Database(tmp_path / "t.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    row = browser_agent.create_run(app.state.db, "first task")
    browser_agent._LIVE_CHAT_RUN[row["id"]] = "run-live"
    try:
        c = TestClient(app)
        r = c.post("/api/browser-agent/run", json={"task": "second task"})
        assert r.status_code == 409
        assert "already" in r.json()["error"].lower()
    finally:
        browser_agent._LIVE_CHAT_RUN.pop(row["id"], None)


def test_a_stale_row_after_restart_does_not_block_new_tasks(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    browser_agent.create_run(db, "old task from before a restart")
    assert living.live_browser_task(db) is None   # not in memory = dead


# ---- API ----------------------------------------------------------------------------------------

def test_api_living_and_kill(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app
    monkeypatch.setattr(browser, "close_worker", lambda bot_id=None: None)
    app = create_app()
    app.state.db = Database(tmp_path / "t.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.runs = RunRegistry()
    c = TestClient(app)
    st = c.get("/api/living").json()
    assert st["state"] == "IDLE"
    out = c.post("/api/kill").json()
    assert out["ok"] is True and out["runs_stopped"] == 0
    json.dumps(st)   # serialisable


def test_verifying_stage_has_a_label_and_is_set_by_the_agent():
    from ora_dot import runs
    assert runs.STAGE_LABELS["verifying"]
    src = (Path(__file__).resolve().parents[1] / "backend" / "ora_dot"
           / "agent.py").read_text()
    assert 'run.set_stage("verifying")' in src
