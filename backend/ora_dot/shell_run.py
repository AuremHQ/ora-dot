"""Shell v2 — how Dot runs one command on the PC (Phase 8).

What the old one-liner (`subprocess.run(..., shell=True)`) could not do:

* a working folder (``cwd``) with a safe default (the user's work folder)
  that is held to the same wall as the file tools;
* a per-call timeout with a hard cap, so a 90 s build is not killed at
  the 60 s default and nothing can ask for "a week";
* live output while it runs, and a way to cancel it;
* output that keeps the START and the END (the error is almost always at
  the end), with stdout and stderr kept apart;
* a kill that takes the WHOLE process group, so a build's grandchildren
  never survive a timeout or a cancel;
* PowerShell (or cmd / bash) chosen by a parameter, never by the model
  splicing text into another shell string.

Nothing here decides whether a command is *allowed* — that is the guard
(scope) and the gate (card). This module only runs what they let through
and reports truthfully what happened.
"""

from __future__ import annotations

import codecs
import contextlib
import math
import os
import re
import shutil
import signal
import subprocess  # nosec B404 — this IS the shell tool
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from . import guard

MAX_TIMEOUT_S = 600          # hard cap on any one command
OUTPUT_LIMIT = 8000          # chars per stream handed back to the model
LIVE_TAIL_CHARS = 4000       # what the live view keeps
_KEEP_FINISHED = 20          # finished runs kept for a late `live()`
SHELLS = ("auto", "powershell", "cmd", "bash")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


# --- small pure helpers --------------------------------------------------

def clamp_timeout(settings, value) -> int:
    """Seconds to allow: the setting by default, else the asked value
    clamped to 1..MAX_TIMEOUT_S. Junk (text, NaN, bool) = the default."""
    default = int(getattr(settings, "tool_timeout_seconds", 60) or 60)
    default = max(1, min(default, MAX_TIMEOUT_S))
    if value is None or isinstance(value, bool):
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(n):
        return default
    if n == float("inf"):
        return MAX_TIMEOUT_S
    return int(max(1, min(n, MAX_TIMEOUT_S)))


def _split(limit: int) -> tuple[int, int]:
    head = max(1, limit // 4)
    return head, max(1, limit - head)


def head_tail(text, limit: int = OUTPUT_LIMIT) -> tuple[str, bool]:
    """``text`` cut to ~``limit`` chars keeping its first quarter and
    last three quarters. Returns (text, was_cut)."""
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text, False
    head_n, tail_n = _split(limit)
    omitted = len(text) - head_n - tail_n
    return (f"{text[:head_n]}\n...[{omitted} chars omitted]...\n"
            f"{text[-tail_n:]}"), True


class _Capture:
    """Bounded stream buffer: first quarter + last three quarters of
    what the process wrote, however much that is."""

    def __init__(self, limit: int = OUTPUT_LIMIT):
        self.head_n, self.tail_n = _split(limit)
        self.head = ""
        self.tail = ""
        self.total = 0

    def feed(self, text: str) -> None:
        self.total += len(text)
        if len(self.head) < self.head_n:
            take = self.head_n - len(self.head)
            self.head += text[:take]
            text = text[take:]
        if text:
            self.tail = (self.tail + text)[-self.tail_n:]

    def render(self) -> tuple[str, bool]:
        kept = len(self.head) + len(self.tail)
        if self.total <= kept:
            return self.head + self.tail, False
        omitted = self.total - kept
        return (f"{self.head}\n...[{omitted} chars omitted]...\n"
                f"{self.tail}"), True


# PowerShell-only syntax the model writes without choosing
# shell=powershell (approval #110: an if/Test-Path command landed in
# cmd.exe and died with 'was unexpected at this time'). Strong markers
# only, so plain cmd/bash text (echo %PATH%, if exist, Hello-World)
# is never rerouted.
_PS_CMDLET = re.compile(
    r"\b(?:Get|Set|New|Remove|Copy|Move|Rename|Test|Select|Where|"
    r"ForEach|Sort|Group|Measure|Write|Read|Out|ConvertTo|ConvertFrom|"
    r"Invoke|Start|Stop|Restart|Push|Pop|Expand|Compress|Resolve|"
    r"Split|Join|Clear|Add|Import|Export|Install|Uninstall|Update|"
    r"Enable|Disable|Register|Unregister)-[A-Z][A-Za-z]+\b")
_PS_SYNTAX = re.compile(
    r"\$env:|\$_\b|\$PS[A-Za-z]*\b|@\{|\[System\.|"
    r"\s-(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|"
    r"and|or|not)\s")


def looks_like_powershell(command: str) -> bool:
    text = str(command or "")
    return bool(_PS_CMDLET.search(text) or _PS_SYNTAX.search(text))


def resolve_shell(command: str, shell: str = "auto") -> str:
    """The shell that will REALLY run this command. ``auto`` (and an
    explicit ``cmd``) carrying PowerShell syntax goes to PowerShell —
    cmd.exe cannot parse it. An explicit bash/powershell choice and
    plain cmd/bash text are left exactly as asked."""
    shell = (shell or "auto").lower()
    if shell in ("auto", "cmd") and looks_like_powershell(command):
        return "powershell"
    return shell


def build_argv(command: str, shell: str = "auto"):
    """What to hand to Popen. ``auto`` = the command string through the
    system shell (as before), unless it is PowerShell syntax, which is
    routed to PowerShell (see resolve_shell). The others are argv
    LISTS, so the command stays one argument and is never re-parsed
    by another shell."""
    shell = (shell or "auto").lower()
    if shell not in SHELLS:
        raise ValueError(f"unknown shell {shell!r}")
    shell = resolve_shell(command, shell)
    if shell == "auto":
        return command
    if shell == "powershell":
        exe = "powershell"
        if os.name != "nt" and shutil.which("pwsh"):
            exe = "pwsh"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command]
    if shell == "cmd":
        return ["cmd", "/c", command]
    return ["bash", "-c", command]


def guard_text(args: dict) -> str:
    """The text the guard and the gate should judge. For the plain shell
    that is the command itself; for a chosen shell it is the equivalent
    `powershell -Command "..."`, which the guard already understands, so
    the wall and the risk check see the real thing."""
    args = args or {}
    command = str(args.get("command", ""))
    shell = resolve_shell(command, str(args.get("shell") or "auto"))
    if shell in ("", "auto"):
        return command
    inner = command.replace('"', '\\"')
    if shell == "powershell":
        return f'powershell -Command "{inner}"'
    if shell == "cmd":
        return f'cmd /c "{inner}"'
    if shell == "bash":
        return f'bash -c "{inner}"'
    return command


def programs(command: str) -> str:
    """The first word of each chain step (`pytest | git`) — what ran,
    with no arguments, so nothing secret can be in it."""
    names = []
    for step in guard.split_chain(str(command or "")):
        words = step.strip().split()
        if words:
            names.append(Path(words[0].strip("\"'")).name or words[0])
    return " | ".join(names)


def cwd_refusal(settings, cwd) -> dict | None:
    """The wall for an EXPLICIT working folder: the same rule as the
    file tools, and never Dot's own data folder (a shell started there
    would see its secrets by relative name)."""
    if cwd in (None, ""):
        return None
    resolved = guard.resolve(settings.workdir, str(cwd))
    if resolved is None:
        return None
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        data = Path(settings.data_dir).resolve()
        if resolved == data or data in resolved.parents:
            return guard.protected_refusal()
    return guard.check_path(settings, resolved)


# --- live registry ---------------------------------------------------------

class _Live:
    def __init__(self, run_id: str, command: str):
        self.run_id = run_id
        self.command = command
        self.started = time.monotonic()
        self.tail = ""
        self.running = True
        self.cancel = threading.Event()
        self.proc: subprocess.Popen | None = None

    def add(self, text: str) -> None:
        self.tail = (self.tail + text)[-LIVE_TAIL_CHARS:]


_LOCK = threading.Lock()
_RUNS: OrderedDict[str, _Live] = OrderedDict()


def _register(run_id: str, command: str) -> _Live | None:
    with _LOCK:
        old = _RUNS.get(run_id)
        if old is not None and old.running:
            return None
        live = _Live(run_id, command)
        _RUNS[run_id] = live
        _RUNS.move_to_end(run_id)
        finished = [k for k, v in _RUNS.items() if not v.running]
        for k in finished[:max(0, len(finished) - _KEEP_FINISHED)]:
            _RUNS.pop(k, None)
        return live


def running_count() -> int:
    with _LOCK:
        return sum(1 for v in _RUNS.values() if v.running)


def live(run_id: str | None = None) -> dict:
    """What a running (or just finished) command has printed so far.
    No id = the most recent run."""
    with _LOCK:
        item = (_RUNS.get(run_id) if run_id
                else (next(reversed(_RUNS.values()), None) if _RUNS
                      else None))
        if item is None:
            return {"running": False, "tail": "", "run_id": run_id}
        return {"running": item.running, "tail": item.tail,
                "run_id": item.run_id, "command": item.command[:200],
                "seconds": round(time.monotonic() - item.started, 1)}


def cancel(run_id: str | None = None) -> bool:
    """Stop a running command (no id = every running one). True when
    something was running and has been told to stop."""
    with _LOCK:
        if run_id:
            one = _RUNS.get(run_id)
            targets = [one] if one is not None else []
        else:
            targets = list(_RUNS.values())
        targets = [t for t in targets if t.running]
    for t in targets:
        t.cancel.set()
    return bool(targets)


def cancel_all() -> int:
    """Stop every running command. Returns how many were told to stop."""
    with _LOCK:
        targets = [v for v in _RUNS.values() if v.running]
    for item in targets:
        item.cancel.set()
    return len(targets)


# --- killing -----------------------------------------------------------------

def _kill_tree(proc) -> None:
    """End the process AND everything it started."""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return
    if os.name == "nt":
        with contextlib.suppress(Exception):
            subprocess.run(  # nosec B603 B607 — fixed taskkill argv
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=10, check=False,
                creationflags=_NO_WINDOW)
        with contextlib.suppress(Exception):
            proc.kill()
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError,
                                 OSError):
            os.killpg(pid, sig)
        if sig == signal.SIGTERM:
            with contextlib.suppress(Exception):
                proc.wait(timeout=0.5)


# --- the run ------------------------------------------------------------------

def _pump(stream, name: str, cap: _Capture, item: _Live, on_output) -> None:
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        try:
            chunk = stream.read(4096)
        except (OSError, ValueError):
            break
        if not chunk:
            break
        text = dec.decode(chunk) if isinstance(chunk, bytes) else chunk
        if not text:
            continue
        cap.feed(text)
        item.add(text)
        if on_output is not None:
            with contextlib.suppress(Exception):
                on_output(name, text)
    with contextlib.suppress(Exception):
        stream.close()


def run(settings, command: str, *, cwd=None, timeout_s=None,
        shell: str = "auto", on_output=None, run_id: str | None = None,
        ) -> dict:
    """Run one command to the end (or timeout / cancel) and say exactly
    what happened. Never raises."""
    command = str(command or "").strip()
    if not command:
        return {"ok": False, "error": "command is empty"}
    shell = resolve_shell(command, str(shell or "auto"))
    try:
        argv = build_argv(command, shell)
    except ValueError:
        return {"ok": False,
                "error": f"unknown shell '{shell}' — use one of "
                         f"{', '.join(SHELLS)}"}
    if shell != "auto":
        exe = argv[0]
        if shutil.which(exe) is None:
            return {"ok": False,
                    "error": f"{exe} is not available on this PC, so the "
                             f"command was not run"}

    base = Path(settings.workdir)
    try:
        asked = guard.resolve(base, str(cwd)) if cwd else base
        folder = (asked if asked is not None else base).resolve()
    except (OSError, ValueError):
        return {"ok": False, "error": f"cannot use that folder: {cwd}"}
    if not folder.is_dir():
        return {"ok": False,
                "error": f"the working folder does not exist or is not "
                         f"a folder: {cwd or folder}"}
    refusal = cwd_refusal(settings, cwd)
    if refusal is not None:
        return refusal

    timeout = clamp_timeout(settings, timeout_s)
    run_id = run_id or f"shell-{uuid.uuid4().hex[:10]}"
    item = _register(run_id, command)
    if item is None:
        return {"ok": False,
                "error": "a command with this id is already running"}

    out_cap, err_cap = _Capture(), _Capture()
    t0 = time.monotonic()
    result: dict
    try:
        flags = _NO_WINDOW | (_NEW_GROUP if os.name == "nt" else 0)
        proc = subprocess.Popen(  # nosec B602 — gated + guarded upstream
            argv, shell=isinstance(argv, str), cwd=str(folder),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, creationflags=flags,
            start_new_session=(os.name != "nt"))
    except Exception as e:  # noqa: BLE001 — a failed start is data
        item.running = False
        return {"ok": False, "error": f"cannot run command: {e}"}
    item.proc = proc
    readers = [
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stdout, "stdout", out_cap, item,
                               on_output)),
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stderr, "stderr", err_cap, item,
                               on_output)),
    ]
    for r in readers:
        r.start()

    state = "done"
    deadline = t0 + timeout
    try:
        while True:
            try:
                proc.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pass
            if item.cancel.is_set():
                state = "cancelled"
                break
            if time.monotonic() >= deadline:
                state = "timeout"
                break
        if state != "done":
            _kill_tree(proc)
        for r in readers:
            r.join(1.0)
        if any(r.is_alive() for r in readers):
            # a leftover child still holds the pipe: end it too
            _kill_tree(proc)
            for r in readers:
                r.join(1.0)
        with contextlib.suppress(Exception):
            proc.wait(timeout=2)
    finally:
        item.running = False

    stdout, cut_o = out_cap.render()
    stderr, cut_e = err_cap.render()
    combined = stdout + ("\n" if stdout and stderr else "") + stderr
    result = {
        "returncode": proc.returncode, "stdout": stdout, "stderr": stderr,
        "output": combined, "truncated": bool(cut_o or cut_e),
        "cwd": str(folder), "shell": shell, "run_id": run_id,
        "duration_s": round(time.monotonic() - t0, 2),
    }
    if state == "timeout":
        result.update(ok=False,
                      error=f"command timed out after {timeout}s")
    elif state == "cancelled":
        result.update(ok=False, cancelled=True,
                      error="command cancelled by the user")
    else:
        result["ok"] = proc.returncode == 0
    return result
