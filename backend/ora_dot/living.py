"""The living system (Phase 9): what is running RIGHT NOW, and a switch
that really stops it.

* ``derive_state`` — IDLE / RUNNING / VERIFYING / HELD, worked out from
  the live sources (chat runs, commands, the takeover hold), never from
  a flag that can drift. ``Machine`` records the outcome of a task
  (DONE or STOPPED) with validated transitions.
* ``status`` — the truthful answer to "what is running?".
* ``kill_switch`` — stop every chat run, command, browser task and
  browser window, drop the holds. Each part reports what it stopped.
* ``live_browser_task`` — the one-browser-task-at-a-time lock.
"""

from __future__ import annotations

import threading

from . import browser, browser_agent, shell_run, takeover

STATES = ("IDLE", "RUNNING", "VERIFYING", "HELD", "DONE", "STOPPED")

_ALLOWED = {
    "IDLE": {"RUNNING"},
    "RUNNING": {"VERIFYING", "HELD", "STOPPED", "IDLE"},
    "VERIFYING": {"DONE", "RUNNING", "HELD", "STOPPED"},
    "HELD": {"RUNNING", "STOPPED"},
    "DONE": {"IDLE", "RUNNING"},
    "STOPPED": {"IDLE", "RUNNING"},
}


def can_transition(a: str, b: str) -> bool:
    return b in _ALLOWED.get(a, set())


def derive_state(*, running: int, verifying: int, commands: int,
                 held: bool) -> str:
    if held:
        return "HELD"
    if verifying:
        return "VERIFYING"
    if running or commands:
        return "RUNNING"
    return "IDLE"


class Machine:
    """The recorded task state. ``go`` refuses an invalid jump."""

    def __init__(self) -> None:
        self.state = "IDLE"
        self.history: list[str] = ["IDLE"]

    def go(self, new: str) -> None:
        if not can_transition(self.state, new):
            raise ValueError(f"cannot go from {self.state} to {new}")
        self.state = new
        self.history = (self.history + [new])[-20:]


_LOCK = threading.Lock()
_MACHINES: dict[str, Machine] = {}


def _machine(settings) -> Machine:
    key = str(getattr(settings, "data_dir", ""))
    with _LOCK:
        return _MACHINES.setdefault(key, Machine())


def _observe(settings, derived: str, stopped: bool = False) -> Machine:
    """Follow the live state. Work that ends is DONE (walking through
    VERIFYING), or STOPPED when the kill switch ended it."""
    m = _machine(settings)
    if derived in ("RUNNING", "VERIFYING", "HELD"):
        if m.state in ("IDLE", "DONE", "STOPPED") and derived != "HELD":
            m.go("RUNNING")
        if derived == "VERIFYING" and m.state == "RUNNING":
            m.go("VERIFYING")
        if derived == "HELD" and m.state == "RUNNING":
            m.go("HELD")
        if derived == "RUNNING" and m.state in ("HELD", "VERIFYING"):
            m.go("RUNNING")
        return m
    if m.state in ("RUNNING", "VERIFYING", "HELD"):
        if stopped:
            m.go("STOPPED")
        else:
            if m.state == "RUNNING":
                m.go("VERIFYING")
            if m.state == "VERIFYING":
                m.go("DONE")
            else:
                m.go("STOPPED")
    return m


def live_browser_task(db) -> dict | None:
    """The browser task driving the browser now, or None. A row left
    'running' by a crash or restart is not live (nothing in memory
    drives it) and never blocks a new task."""
    if db is None:
        return None
    for rid in list(browser_agent._LIVE_CHAT_RUN):
        row = browser_agent.get_run(db, rid)
        if row and row.get("status") not in browser_agent.TERMINAL_STATUSES:
            return row
    return None


def status(settings, registry, db=None, bot_id: str = "main") -> dict:
    runs = registry.active_runs() if registry is not None else []
    running = [{"run_id": r.id, "message": r.message[:120],
                "stage": r.stage, "status": r.status} for r in runs]
    verifying = sum(1 for r in runs if r.stage == "verifying")
    shell = shell_run.running_count()
    hold = takeover.status(settings, bot_id)
    held = bool(hold.get("held"))
    derived = derive_state(running=len(running), verifying=verifying,
                           commands=shell, held=held)
    machine = _observe(settings, derived)
    parts = []
    if held:
        what = {"login": "a login page", "captcha": "a CAPTCHA",
                "payment": "a payment page"}.get(hold.get("kind"), "a wall")
        parts.append(f"The browser is on hold at {what}"
                     f"{' (' + hold['url'] + ')' if hold.get('url') else ''}"
                     " — waiting for you.")
    for r in running:
        parts.append(f"Working on \"{r['message']}\" ({r['stage']}).")
    if shell:
        live = shell_run.live()
        cmd = live.get("command") or "a command"
        parts.append(f"Running command: {cmd}")
    task = live_browser_task(db)
    if task:
        parts.append(f"Browser task #{task['id']} is running.")
    if not parts:
        parts.append("Nothing is running right now.")
    return {"state": derived, "last_outcome": machine.state
            if machine.state in ("DONE", "STOPPED") else None,
            "running": running, "shell": shell, "held": held,
            "browser_task": task["id"] if task else None,
            "summary": " ".join(parts)}


def kill_switch(settings, registry, db=None) -> dict:
    """Stop everything Dot is doing. Safe to call when nothing runs."""
    runs_stopped = 0
    if registry is not None:
        for run in registry.active_runs():
            _, reason = registry.request_stop(run.id)
            if reason == "requested":
                runs_stopped += 1
    tasks_stopped = 0
    if db is not None:
        for rid in list(browser_agent._LIVE_CHAT_RUN):
            if browser_agent.stop_run(db, rid) is not None:
                tasks_stopped += 1
    commands = shell_run.cancel_all()
    holds = takeover.drop_all(settings)
    closed = True
    try:
        browser.close_worker(None)
    except Exception:  # noqa: BLE001 — report, never raise from a stop
        closed = False
    m = _machine(settings)
    if m.state in ("RUNNING", "VERIFYING", "HELD"):
        m.go("STOPPED")
    return {"ok": True, "runs_stopped": runs_stopped,
            "browser_tasks_stopped": tasks_stopped,
            "commands_stopped": commands, "browser_closed": closed,
            "hold_released": holds > 0, "state": "STOPPED"
            if m.state == "STOPPED" else m.state}
