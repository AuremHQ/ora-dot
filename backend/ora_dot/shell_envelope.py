"""Shell V2 S2 — result envelope, fail-fast, tree-kill.

Layer over ``shell_run`` (transport Lane A ka hai; ye module uske
helpers — normalize/build_argv/clamp/cwd wall/kill — reuse karta hai,
wrapper ko chhuta nahi). Har run ek standard envelope deta hai:

    {ok, exit_code, shell, stdout_head, stdout_tail, stderr,
     duration_ms, truncated, error_class, artifact_id}

Fake success sabse bada violation hai: ``exit_code`` hamesha
propagated native code hai, masked-0 kabhi nahi. Jo fail hua wo
ok=False + sahi error_class ke saath aayega — chup-chaap fail ya
andha wait dono banned hain.
"""

from __future__ import annotations

import codecs
import contextlib
import os
import re
import shutil
import subprocess  # nosec B404 — ye shell tool ka hissa hai
import threading
import time
import uuid
from pathlib import Path

from . import shell_run

HEAD_CHARS = 4096
TAIL_CHARS = 12288
_CAPTURE_LIMIT = HEAD_CHARS + TAIL_CHARS   # _Capture: 1/4 head, 3/4 tail

ERROR_CLASSES = (
    "spawn-fail", "timeout", "logic", "network", "flaky",
    "elevation", "policy-block", "injection-block", "interactive",
)

_CLASS_PATTERNS = (
    ("elevation", re.compile(
        r"access is denied|run as administrator|requires elevation|"
        r"permission denied.*administrator|elevated", re.IGNORECASE)),
    ("policy-block", re.compile(
        r"running scripts is disabled|execution policy|"
        r"cannot be loaded because.*disabled", re.IGNORECASE)),
    ("injection-block", re.compile(
        r"injection|blocked by guard|protected path", re.IGNORECASE)),
    ("flaky", re.compile(
        r"connection reset|temporarily unavailable|try again|"
        r"resource temporarily", re.IGNORECASE)),
    ("network", re.compile(
        r"could not resolve host|name or service not known|"
        r"network is unreachable|connection refused|timed out.*connect|"
        r"no route to host", re.IGNORECASE)),
    ("interactive", re.compile(
        r"\(y/n\)|continue\?|are you sure|press enter|"
        r"waiting for input", re.IGNORECASE)),
)

# Retry sirf in classes par, aur sirf read-only command ka ek baar.
_RETRYABLE = ("spawn-fail", "flaky", "network")


def classify_error(text: str) -> str:
    """stderr/error text se error_class. Pehchan na ho to 'logic' —
    jhoothi class kabhi nahi."""
    text = str(text or "")
    for name, pattern in _CLASS_PATTERNS:
        if pattern.search(text):
            return name
    return "logic"


def _split_head_tail(text: str) -> tuple[str, str, bool]:
    text = str(text or "")
    if len(text) <= HEAD_CHARS:
        return text, "", False
    return text[:HEAD_CHARS], text[-TAIL_CHARS:], True


def envelope_from_result(result: dict) -> dict:
    """Existing shell_run.run() result ko standard envelope me badlo.
    exit_code returncode se aata hai — result ok=False ho aur code
    gayab ho to bhi masked-0 nahi banta (None rehta hai, sach)."""
    result = result or {}
    head, tail, cut = _split_head_tail(result.get("stdout") or "")
    exit_code = result.get("returncode", result.get("exit_code"))
    ok = bool(result.get("ok")) and exit_code in (0, None)
    if exit_code not in (0, None):
        ok = False
    error_class = None
    if not ok:
        if result.get("cancelled"):
            error_class = "logic"
        elif "timed out" in str(result.get("error") or ""):
            error_class = "timeout"
        else:
            error_class = classify_error(
                f"{result.get('stderr') or ''} {result.get('error') or ''}")
    duration_ms = result.get("duration_ms")
    if duration_ms is None and result.get("duration_s") is not None:
        duration_ms = round(float(result["duration_s"]) * 1000)
    return {
        "ok": ok,
        "exit_code": exit_code,
        "shell": result.get("shell") or "auto",
        "stdout_head": head,
        "stdout_tail": tail,
        "stderr": str(result.get("stderr") or ""),
        "duration_ms": int(duration_ms or 0),
        "truncated": bool(result.get("truncated") or cut),
        "error_class": error_class,
        "artifact_id": result.get("run_id") or f"shell-{uuid.uuid4().hex[:10]}",
    }


def _pump(stream, cap, activity: dict) -> None:
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        try:
            chunk = stream.read(4096)
        except (OSError, ValueError):
            break
        if not chunk:
            break
        text = dec.decode(chunk) if isinstance(chunk, bytes) else chunk
        if text:
            cap.feed(text)
            activity["last"] = time.monotonic()
    with contextlib.suppress(Exception):
        stream.close()


def _run_once(settings, command, *, cwd, timeout_s, shell_name,
              idle_timeout_s) -> dict:
    # Param ka naam shell_name hai: shell= kwarg bandit B604 false
    # positive deta hai (ye subprocess shell=True nahi hai).
    shell = shell_name
    t0 = time.monotonic()
    artifact_id = f"shell-{uuid.uuid4().hex[:10]}"

    def _fail(error_class, error, exit_code=None, shell_name=shell):
        return {
            "ok": False, "exit_code": exit_code, "shell": shell_name,
            "stdout_head": "", "stdout_tail": "", "stderr": error,
            "duration_ms": round((time.monotonic() - t0) * 1000),
            "truncated": False, "error_class": error_class,
            "artifact_id": artifact_id,
        }

    command = str(command or "").strip()
    if not command:
        return _fail("logic", "command is empty")
    # F-22: the wall runs inside the spawner too, not only in dispatch.
    wall = shell_run.scope_wall(settings, command, shell, cwd)
    if wall is not None:
        return _fail("injection-block",
                     str(wall.get("error") or "refused by the scope wall"))
    normalized = shell_run.normalize_windows_command(command, shell)
    if not normalized["ok"]:
        return _fail("injection-block", normalized["error"])
    command = normalized["command"]
    shell = shell_run.resolve_shell(command, normalized["shell"])
    try:
        argv = shell_run.build_argv(command, shell)
    except ValueError:
        return _fail("logic", f"unknown shell '{shell}'")
    if shell != "auto" and shutil.which(argv[0]) is None:
        # Fail-fast: shell hi nahi hai to andha wait nahi, turant sach.
        return _fail("spawn-fail",
                     f"{argv[0]} is not available on this PC, so the "
                     f"command was not run", shell_name=shell)

    base = Path(settings.workdir)
    try:
        asked = shell_run.guard.resolve(base, str(cwd)) if cwd else base
        folder = (asked if asked is not None else base).resolve()
    except (OSError, ValueError):
        return _fail("logic", f"cannot use that folder: {cwd}")
    if not folder.is_dir():
        return _fail("logic", "the working folder does not exist or "
                              f"is not a folder: {cwd or folder}")
    refusal = shell_run.cwd_refusal(settings, cwd)
    if refusal is not None:
        return _fail("injection-block",
                     str(refusal.get("error") or "folder refused"))

    timeout = shell_run.clamp_timeout(settings, timeout_s)
    out_cap = shell_run._Capture(_CAPTURE_LIMIT)
    err_cap = shell_run._Capture(_CAPTURE_LIMIT)
    activity = {"last": time.monotonic()}
    flags = shell_run._NO_WINDOW | (
        shell_run._NEW_GROUP if os.name == "nt" else 0)
    try:
        proc = subprocess.Popen(  # nosec B602 — gated + guarded upstream
            argv, shell=isinstance(argv, str), cwd=str(folder),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, creationflags=flags,
            start_new_session=(os.name != "nt"))
    except Exception as e:  # noqa: BLE001 — spawn fail data hai
        return _fail("spawn-fail", f"cannot run command: {e}",
                     shell_name=shell)

    readers = [
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stdout, out_cap, activity)),
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stderr, err_cap, activity)),
    ]
    for r in readers:
        r.start()

    state = "done"
    deadline = t0 + timeout
    while True:
        try:
            proc.wait(timeout=0.05)
            break
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        if now >= deadline:
            state = "timeout"
            break
        if idle_timeout_s and now - activity["last"] >= idle_timeout_s:
            # Output ruk gaya, process zinda hai — sawal poochh raha
            # hai (interactive), hang karne ki jagah sach batao.
            state = "interactive"
            break
    if state != "done":
        shell_run._kill_tree(proc)
    for r in readers:
        r.join(1.0)
    if any(r.is_alive() for r in readers):
        shell_run._kill_tree(proc)
        for r in readers:
            r.join(1.0)
    with contextlib.suppress(Exception):
        proc.wait(timeout=2)

    stdout, cut_o = out_cap.render()
    stderr, cut_e = err_cap.render()
    head, tail, cut = _split_head_tail(stdout)
    exit_code = proc.returncode
    ok = state == "done" and exit_code == 0
    if ok:
        error_class = None
    elif state in ("timeout", "interactive"):
        error_class = state
    else:
        error_class = classify_error(stderr)
    return {
        "ok": ok,
        "exit_code": exit_code,
        "shell": shell,
        "stdout_head": head,
        "stdout_tail": tail,
        "stderr": stderr,
        "duration_ms": round((time.monotonic() - t0) * 1000),
        "truncated": bool(cut_o or cut_e or cut),
        "error_class": error_class,
        "artifact_id": artifact_id,
    }


def run_envelope(settings, command: str, *, cwd=None, timeout_s=None,
                 shell: str = "auto", idle_timeout_s=None,
                 read_only: bool = False) -> dict:
    """Ek command chalao, standard envelope do. Retry policy: sirf
    read-only command, sirf ek baar, sirf spawn/flaky/network class
    par. Write command ka retry MANA hai (double-effect khatra)."""
    env = _run_once(settings, command, cwd=cwd, timeout_s=timeout_s,
                    shell_name=shell, idle_timeout_s=idle_timeout_s)
    if (read_only and not env["ok"]
            and env["error_class"] in _RETRYABLE):
        env = _run_once(settings, command, cwd=cwd,
                        timeout_s=timeout_s, shell_name=shell,
                        idle_timeout_s=idle_timeout_s)
    return env
