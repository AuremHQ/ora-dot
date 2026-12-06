"""Fire with the app closed / the PC asleep (v2 item 7.3).

The in-app loop only runs while Dot is open. On Windows, Dot also
registers real Windows Scheduled Tasks, so a due task fires even
when the app is closed — and wakes the PC from sleep to do it
(WakeToRun). Each registered task runs one headless command:

    python -m ora_dot.scheduler_cli --task <id>     (one Dot task)
    python -m ora_dot.scheduler_cli --due            (sweeper: all due)

One Windows task per Dot task, for the kinds Windows can express
exactly (daily / weekly / once). Interval and cron tasks are covered
by a single sweeper task that runs every 15 minutes with WakeToRun —
a cron expression has no exact Windows trigger, so the sweeper is
the honest mapping, and it also catches any run the per-task
trigger missed while the PC was off.

Windows-only, on purpose: every public function returns
{"ok": False, "error": "Windows only ..."} on any other OS instead
of touching subprocess. The Linux VM therefore runs the same code
paths (import, build the XML, validate) but never registers anything
— the real registration is proven by unit tests here and by the PC
test plan in docs/scheduler-windows-test-plan.md.

PowerShell notes: Register-ScheduledTask takes the task XML as a
string, so no .xml file is ever written to disk. Tasks run as the
logged-in user (InteractiveToken) and only when the user is logged
on — waking a fully logged-off PC to run Dot would need stored
credentials, which this build deliberately does not do (see the test
plan's open question). DisallowStartIfOnBatteries is false, so a
laptop on battery still wakes for its tasks.
"""

import subprocess
import sys
import xml.sax.saxutils as sax
from datetime import datetime, timedelta
from pathlib import Path

TASK_PREFIX = "ORA Dot - "
SWEEPER_NAME = "ORA Dot Scheduler"
_TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"

WEEKDAY_XML = {
    0: "Monday", 1: "Tuesday", 2: "Wednesday", 3: "Thursday",
    4: "Friday", 5: "Saturday", 6: "Sunday",
}

WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def is_windows() -> bool:
    return sys.platform == "win32"


def windows_task_name(task_id: int) -> str:
    return f"{TASK_PREFIX}Task {task_id}"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _not_windows() -> dict:
    return {"ok": False,
            "error": "Windows Task Scheduler is only available on "
                     "Windows — this PC is not Windows, so no task "
                     "was registered."}


def _powershell(script: str, timeout: int = 60) -> dict:
    """Run one PowerShell command, return {ok, stdout, stderr}."""
    try:
        # No visible console: scheduled-task setup runs behind the
        # scenes, never as a PowerShell window on the desktop.
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-Command", script],
            capture_output=True, text=True, timeout=timeout, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "stdout": "", "stderr": str(e)}
    return {"ok": proc.returncode == 0, "stdout": proc.stdout or "",
            "stderr": proc.stderr or ""}


def _xml_escape(value: str) -> str:
    return sax.escape(str(value), {'"': "&quot;"})


def _start_boundary(dt: datetime) -> str:
    """Task Scheduler wants local time without an offset, seconds
    included: 2026-11-27T08:00:00."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def build_trigger_xml(task: dict, now: datetime | None = None) -> str | None:
    """The <Triggers> body for one Dot task, or None when Windows has
    no exact trigger for this kind (interval / cron — the sweeper
    covers those). ``now`` is local time; tests pass it in."""
    now = now or datetime.now().astimezone()
    kind = task.get("schedule_kind")
    value = str(task.get("schedule_value", ""))
    if kind == "daily":
        try:
            hh, mm = value.strip().split(":")
            at = now.replace(hour=int(hh), minute=int(mm), second=0,
                             microsecond=0)
        except (ValueError, AttributeError):
            return None
        if at <= now:
            at += timedelta(days=1)
        return (
            "<CalendarTrigger>"
            f"<StartBoundary>{_start_boundary(at)}</StartBoundary>"
            "<Enabled>true</Enabled>"
            "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"
            "</CalendarTrigger>"
        )
    if kind == "weekly":
        # Value: "Mon 09:00".
        try:
            day_name, clock = value.strip().split(None, 1)
            weekday = WEEKDAY_SHORT.index(day_name[:3].title())
            hh, mm = clock.strip().split(":")
            at = now.replace(hour=int(hh), minute=int(mm), second=0,
                             microsecond=0)
        except (ValueError, AttributeError):
            return None
        days_ahead = (weekday - now.weekday()) % 7
        at += timedelta(days=days_ahead)
        if at <= now:
            at += timedelta(days=7)
        day_xml = WEEKDAY_XML[weekday]
        return (
            "<CalendarTrigger>"
            f"<StartBoundary>{_start_boundary(at)}</StartBoundary>"
            "<Enabled>true</Enabled>"
            "<ScheduleByWeek>"
            f"<DaysOfWeek><{day_xml} /></DaysOfWeek>"
            "<WeeksInterval>1</WeeksInterval>"
            "</ScheduleByWeek>"
            "</CalendarTrigger>"
        )
    if kind == "once":
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return None
        # The stored ISO carries its offset; the trigger boundary is
        # local time in the same zone as `now` (in production `now`
        # IS the PC's local time, so this is a no-op there).
        if at.tzinfo is not None:
            at = at.astimezone(now.tzinfo).replace(tzinfo=None)
        if at <= now.replace(tzinfo=None):
            return None
        return (
            "<TimeTrigger>"
            f"<StartBoundary>{_start_boundary(at)}</StartBoundary>"
            "<Enabled>true</Enabled>"
            "</TimeTrigger>"
        )
    return None


def build_sweeper_trigger_xml(now: datetime | None = None) -> str:
    """The sweeper fires every 15 minutes, all day — the safety net
    for interval / cron tasks and for any run missed while the PC
    was off."""
    now = now or datetime.now().astimezone()
    start = now.replace(minute=0, second=0, microsecond=0)
    return (
        "<TimeTrigger>"
        f"<StartBoundary>{_start_boundary(start)}</StartBoundary>"
        "<Enabled>true</Enabled>"
        "<Repetition><Interval>PT15M</Interval><Duration>P1D</Duration>"
        "<StopAtDurationEnd>false</StopAtDurationEnd></Repetition>"
        "</TimeTrigger>"
    )


def build_task_xml(*, name: str, description: str, command: str,
                   arguments: str, working_dir: str,
                   triggers_xml: str) -> str:
    """A full Task Scheduler XML document (version 1.2). WakeToRun is
    the point: the trigger wakes the PC from sleep. ExecutionTimeLimit
    is one hour — a model run can take minutes, and a stuck run must
    not hold the PC awake forever."""
    return (
        '<?xml version="1.0" encoding="UTF-16"?>'
        f'<Task version="1.2" xmlns="{_TASK_NS}">'
        "<RegistrationInfo>"
        f"<Description>{_xml_escape(description)}</Description>"
        "<Author>ORA Dot</Author>"
        "</RegistrationInfo>"
        f"<Triggers>{triggers_xml}</Triggers>"
        "<Principals>"
        '<Principal id="Author">'
        "<LogonType>InteractiveToken</LogonType>"
        "<RunLevel>LeastPrivilege</RunLevel>"
        "</Principal>"
        "</Principals>"
        "<Settings>"
        '<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>'
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
        "<AllowHardTerminate>true</AllowHardTerminate>"
        "<StartWhenAvailable>true</StartWhenAvailable>"
        "<RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>"
        "<WakeToRun>true</WakeToRun>"
        "<ExecutionTimeLimit>PT1H</ExecutionTimeLimit>"
        "<Priority>7</Priority>"
        "</Settings>"
        "<Actions Context=\"Author\">"
        "<Exec>"
        f"<Command>{_xml_escape(command)}</Command>"
        f"<Arguments>{_xml_escape(arguments)}</Arguments>"
        f"<WorkingDirectory>{_xml_escape(working_dir)}</WorkingDirectory>"
        "</Exec>"
        "</Actions>"
        "</Task>"
    )


def _runner_command(install_dir: Path) -> tuple[str, str]:
    """(python exe, working dir) for the headless runner: the venv
    Python if the install has one, else the system Python."""
    venv_python = install_dir / ".venv" / "Scripts" / "python.exe"
    if venv_python.exists():
        return str(venv_python), str(install_dir / "backend")
    return "python.exe", str(install_dir / "backend")


def register_task(task: dict, *, install_dir: Path | None = None,
                  now: datetime | None = None) -> dict:
    """Register (or re-register) the Windows task for one Dot task.
    Returns {"ok": True, "windows_task": name} or {"ok": False,
    "error": ...} — including "no exact Windows trigger", which is
    not a failure: the sweeper covers that kind."""
    if not is_windows():
        return _not_windows()
    install_dir = install_dir or repo_root()
    triggers = build_trigger_xml(task, now=now)
    if triggers is None:
        return {"ok": False, "error": "no exact Windows trigger for "
                f"schedule {task.get('schedule_kind')} "
                f"{task.get('schedule_value')} — the sweeper covers it",
                "covered_by_sweeper": True}
    command, working_dir = _runner_command(install_dir)
    xml = build_task_xml(
        name=windows_task_name(task["id"]),
        description=f"ORA Dot scheduled task: {task.get('name', '')} — "
                    f"{task.get('instruction', '')[:200]}",
        command=command,
        arguments=f"-m ora_dot.scheduler_cli --task {task['id']}",
        working_dir=working_dir,
        triggers_xml=triggers)
    script = (
        "$xml = @'\n" + xml + "\n'@\n"
        "Register-ScheduledTask -TaskName "
        f"'{windows_task_name(task['id'])}' -Xml $xml -Force "
        "| Out-Null; if ($?) { 'registered' }")
    result = _powershell(script)
    if not result["ok"]:
        return {"ok": False,
                "error": "Register-ScheduledTask failed: "
                         f"{result['stderr'].strip()[:300]}"}
    return {"ok": True, "windows_task": windows_task_name(task["id"])}


def register_sweeper(*, install_dir: Path | None = None,
                     now: datetime | None = None) -> dict:
    """Register the 15-minute sweeper (covers interval / cron tasks
    and catches missed runs)."""
    if not is_windows():
        return _not_windows()
    install_dir = install_dir or repo_root()
    command, working_dir = _runner_command(install_dir)
    xml = build_task_xml(
        name=SWEEPER_NAME,
        description="ORA Dot scheduler sweeper — runs any Dot task "
                    "that is due, every 15 minutes, waking the PC.",
        command=command,
        arguments="-m ora_dot.scheduler_cli --due",
        working_dir=working_dir,
        triggers_xml=build_sweeper_trigger_xml(now=now))
    script = (
        "$xml = @'\n" + xml + "\n'@\n"
        "Register-ScheduledTask -TaskName "
        f"'{SWEEPER_NAME}' -Xml $xml -Force "
        "| Out-Null; if ($?) { 'registered' }")
    result = _powershell(script)
    if not result["ok"]:
        return {"ok": False,
                "error": "Register-ScheduledTask failed: "
                         f"{result['stderr'].strip()[:300]}"}
    return {"ok": True, "windows_task": SWEEPER_NAME}


def unregister_task(name: str) -> dict:
    """Remove one Windows task by name. Missing is fine — the sync
    treats it as already gone."""
    if not is_windows():
        return _not_windows()
    result = _powershell(
        "Unregister-ScheduledTask -TaskName "
        f"'{name}' -Confirm:$false -ErrorAction SilentlyContinue; "
        "'done'")
    if not result["ok"]:
        return {"ok": False,
                "error": f"could not remove {name}: "
                         f"{result['stderr'].strip()[:300]}"}
    return {"ok": True, "windows_task": name}


def list_registered() -> dict:
    """Windows task names starting with the ORA Dot prefix."""
    if not is_windows():
        return _not_windows()
    result = _powershell(
        "Get-ScheduledTask | Where-Object { $_.TaskName -like "
        "'" + TASK_PREFIX + "*'} | Select-Object -ExpandProperty TaskName")
    if not result["ok"]:
        return {"ok": False,
                "error": f"could not list tasks: "
                         f"{result['stderr'].strip()[:300]}"}
    names = [line.strip() for line in result["stdout"].splitlines()
             if line.strip()]
    return {"ok": True, "windows_tasks": names}


def windows_status(db, *, install_dir: Path | None = None) -> dict:
    """What the user sees in the Scheduled Tasks pane: whether this
    OS can do it, which Dot tasks are enabled, and which Windows
    tasks exist. On non-Windows the answer is honest, not an error
    page — the in-app loop still runs tasks while Dot is open."""
    from . import scheduler

    tasks = scheduler.list_tasks(db)
    enabled = [t for t in tasks if t["enabled"]]
    if not is_windows():
        return {"ok": True, "supported": False,
                "reason": "Windows Task Scheduler is only available "
                          "on Windows. On this PC, scheduled tasks "
                          "run while Dot is open.",
                "enabled_tasks": len(enabled),
                "windows_tasks": []}
    listed = list_registered()
    return {"ok": True, "supported": True,
            "enabled_tasks": len(enabled),
            "windows_tasks": listed.get("windows_tasks", []),
            "install_dir": str(install_dir or repo_root())}


def sync_windows_tasks(db, *, install_dir: Path | None = None,
                       now: datetime | None = None) -> dict:
    """Reconcile Windows tasks with Dot tasks: register what is
    enabled and missing, remove Windows tasks whose Dot task is gone
    or disabled, and keep the sweeper registered while any enabled
    task needs it (interval / cron) — or while any enabled task
    exists at all, as the missed-run safety net. Returns a plain
    summary of what changed; a failure on one task never stops the
    rest."""
    if not is_windows():
        return _not_windows()
    from . import scheduler

    install_dir = install_dir or repo_root()
    tasks = scheduler.list_tasks(db)
    enabled = [t for t in tasks if t["enabled"]]
    listed = list_registered()
    existing = set(listed.get("windows_tasks", []))
    wanted = {windows_task_name(t["id"]) for t in enabled}
    registered, skipped, removed, errors = [], [], [], []
    for task in enabled:
        name = windows_task_name(task["id"])
        if name in existing:
            skipped.append(name)
            continue
        result = register_task(task, install_dir=install_dir, now=now)
        if result["ok"]:
            registered.append(name)
        elif result.get("covered_by_sweeper"):
            skipped.append(name + " (sweeper)")
        else:
            errors.append(f"{name}: {result['error']}")
    stale = {n for n in existing
             if n.startswith(TASK_PREFIX) and n != SWEEPER_NAME
             and n not in wanted}
    for name in sorted(stale):
        result = unregister_task(name)
        if result["ok"]:
            removed.append(name)
        else:
            errors.append(f"{name}: {result['error']}")
    if enabled:
        sweep = register_sweeper(install_dir=install_dir, now=now)
        if sweep["ok"] and SWEEPER_NAME not in existing:
            registered.append(SWEEPER_NAME)
        elif not sweep["ok"]:
            errors.append(f"{SWEEPER_NAME}: {sweep['error']}")
    return {"ok": not errors, "registered": registered,
            "already_registered": sorted(skipped),
            "removed": removed, "errors": errors,
            "windows_tasks": sorted(wanted | {SWEEPER_NAME}
                                    if enabled else set())}
