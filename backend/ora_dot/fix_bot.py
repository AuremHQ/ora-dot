"""Fix Bot — instant catch (Dec 17).

Chain: tool/command error -> turant (instantly) a fix-bot event ->
for PowerShell compound-command mangling, an auto-retry as simple
commands with corrected quoting -> fixed / could_not_fix.

Contract (other lanes depend on this):
    record(event: dict) -> dict
    recent(limit=20) -> list[dict]      (newest first)
    update(event_id, **fields) -> dict | None
    clear_for_tests() -> None

Event fields: id, ts (epoch float), updated_ts, tool, title,
step, status (caught|waiting|fixing|retrying|fixed|
could_not_fix|needs_approval), reason (waiting ki wajah),
detail (scrubbed via audit.redact +
provider-token shapes, capped 500, no secrets), plus live
progress derived from the REAL status (Teji 2026-12-18 18:15,
popup me % dikhna chahiye, fake % kabhi nahi): stage_index/
stage_total (caught=1/3, fixing/retrying/needs_approval=2/3,
fixed/could_not_fix=3/3), stage_label, progress_percent =
completed stages ka hissa (0 / 33 / 100) + retry pieces ka asal
progress_done/progress_total hissa jab woh measured ho.

In-memory, bounded 50, thread-safe, FAIL-OPEN: nothing here ever
raises into the tool path. Events are a live feed, not the audit
log — the audit log stays the record of every action.

Shell-mangling retry safety: a piece is auto-retried ONLY when
guard.classify(shell_run.guard_text(piece as powershell)) == "read"
for EVERY piece. One mutating/dangerous piece -> needs_approval,
no retry at all; the approval gate is untouched. Max 1 retry
round, max 5 pieces. On failure the ORIGINAL error is preserved.
"""

import contextlib
import contextvars
import re
import threading
import time
import uuid
from collections import deque

from . import audit, guard, shell_run

STATUSES = ("caught", "waiting", "fixing", "retrying", "fixed",
            "could_not_fix", "needs_approval")
# Teji 2026-12-18 19:22: popup 0% par bahut der atka raha.
# Generic tool failure sirf "caught" record hota tha aur use
# aage badhane wala koi nahi tha (sirf shell-mangling retry
# update karta hai) — popup 15 min "fixing it, 0%" jhooth
# dikhata tha. Sach: pakda gaya, auto-fix chal hi nahi raha.
# Aisi event ab "waiting" hai wajah ke saath; purana latka
# "caught" bhi itni der baad waiting ban jata hai.
WAITING_REASON = (
    "No auto-fix is running for this error yet. Sentinel "
    "starts a fix job after the same error repeats, and its "
    "auto-fix switch must be on.")
STALE_CAUGHT_SECONDS = 60
MAX_EVENTS = 50
MAX_PIECES = 5
_DETAIL_CAP = 500

# audit.redact covers key=value / Bearer / cookie shapes; a bare
# provider key in free text needs these too (same set sentinel
# hooks scrub with). Whole pair goes, key name included.
_SECRET_SHAPE = re.compile(
    r"(?i)(\b(?:key|token|secret|password|passwd)\s*[:=]\s*)\S+"
    r"|\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|odd_[A-Za-z0-9_-]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")

# Card scope (Teji Dec 17): gap card sirf usi user ki screen par
# jahan gap mila. Scope = audit actor normalized: "user:<id>" member
# ka apna, baaki sab (desktop/device/ora-dot) owner ki screens.
# ContextVar taaki nested shell-retry bhi usi user ke naam lage.
_SCOPE = contextvars.ContextVar("_FIX_BOT_SCOPE", default="owner")


def normalize_scope(actor) -> str:
    text = str(actor or "").strip()
    return text if re.fullmatch(r"user:\d+", text) else "owner"


@contextlib.contextmanager
def scope_context(actor):
    token = _SCOPE.set(normalize_scope(actor))
    try:
        yield
    finally:
        _SCOPE.reset(token)


_lock = threading.Lock()
_events: deque = deque(maxlen=MAX_EVENTS)


def _scrub(value, cap=_DETAIL_CAP) -> str:
    try:
        text = _SECRET_SHAPE.sub("[REDACTED]",
                                 audit.redact(str(value or "")))
    except Exception:  # noqa: BLE001 — fail-open
        text = str(value or "")
    return text[:cap]


_STAGE = {"caught": (1, "caught"),
          "waiting": (1, "caught — waiting"),
          "fixing": (2, "fixing"), "retrying": (2, "retrying"),
          "needs_approval": (2, "waiting for approval"),
          "fixed": (3, "fixed"), "could_not_fix": (3, "could not fix")}
STAGE_TOTAL = 3


def _progress(status, event):
    """(stage_index, stage_label, done, total, percent) — percent
    sirf completed stages + measured retry pieces se banta hai;
    koi time-based ya invented % nahi."""
    index, label = _STAGE[status]
    try:
        total = max(0, int(event.get("progress_total") or 0))
    except (TypeError, ValueError):
        total = 0
    try:
        done = max(0, int(event.get("progress_done") or 0))
    except (TypeError, ValueError):
        done = 0
    done = min(done, total) if total else 0
    if index >= STAGE_TOTAL:
        percent = 100
    else:
        frac = (done / total) if (total and index == 2) else 0.0
        percent = round(((index - 1) + frac) / STAGE_TOTAL * 100)
    return index, label, done, total, percent


def _clean(event: dict) -> dict:
    status = str(event.get("status") or "caught")
    if status not in STATUSES:
        status = "caught"
    try:
        ts = float(event.get("ts"))
    except (TypeError, ValueError):
        ts = time.time()
    try:
        updated_ts = float(event.get("updated_ts"))
    except (TypeError, ValueError):
        updated_ts = ts
    index, label, done, total, percent = _progress(status, event)
    return {
        "id": str(event.get("id") or uuid.uuid4().hex[:12]),
        "ts": ts,
        "updated_ts": max(updated_ts, ts),
        "stage_index": index,
        "stage_total": STAGE_TOTAL,
        "stage_label": label,
        "progress_done": done,
        "progress_total": total,
        "progress_percent": percent,
        "tool": _scrub(event.get("tool"), 80),
        "title": _scrub(event.get("title"), 200),
        "step": _scrub(event.get("step"), 80),
        "status": status,
        "detail": _scrub(event.get("detail")),
        "reason": _scrub(event.get("reason"), 300),
        "scope": normalize_scope(event.get("scope") or _SCOPE.get()),
    }


def record(event=None, tool="", title="", step="",
           status="caught", detail="", reason="", scope=None,
           progress_done=0, progress_total=0, ts=None,
           **_extra) -> dict:
    """Record one fix-bot event instantly. Never raises.

    Both contracts: record({...}) (instant catch) and
    record(tool=..., title=..., step=..., status=..., detail=...)
    (status-card API, merged in main via PR #266)."""
    try:
        if not isinstance(event, dict):
            event = {"tool": event if isinstance(event, str) else tool,
                     "title": title, "step": step,
                     "status": status, "detail": detail,
                     "reason": reason,
                     "scope": scope, "ts": ts,
                     "progress_done": progress_done,
                     "progress_total": progress_total}
        clean = _clean(event)
        with _lock:
            _events.append(clean)
        return dict(clean)
    except Exception:  # noqa: BLE001 — fail-open, never break a tool
        return {"id": "", "ts": time.time(),
                "updated_ts": time.time(), "tool": "", "title": "",
                "step": "", "status": "caught", "detail": "",
                "stage_index": 1, "stage_total": STAGE_TOTAL,
                "stage_label": "caught", "progress_done": 0,
                "progress_total": 0, "progress_percent": 0,
                "reason": "", "scope": "owner"}


def recent(limit: int = 20, scope=None) -> list[dict]:
    """Newest first, at most ``limit`` (clamped 0..50). ``scope``
    diya to sirf usi user ke events — card dusre user ko nahi."""
    try:
        n = max(0, min(int(limit), MAX_EVENTS))
    except (TypeError, ValueError):
        n = 20
    if not n:
        return []
    with _lock:
        now = time.time()
        for e in _events:
            if e.get("status") == "caught" and \
                    now - float(e.get("updated_ts") or now) \
                    > STALE_CAUGHT_SECONDS:
                # Latka caught: koi fixer aaya hi nahi. Sach
                # dikhao — waiting, wajah ke saath.
                e.update(_clean({**e, "status": "waiting",
                                 "step": "caught — waiting",
                                 "reason": e.get("reason")
                                 or WAITING_REASON}))
        events = [dict(e) for e in _events]
    if scope is not None:
        want = normalize_scope(scope)
        events = [e for e in events if e.get("scope") == want]
    return events[-n:][::-1]


def update(event_id, **fields) -> dict | None:
    """Update one event in place (id/ts are identity, kept).
    Returns the updated copy, or None when unknown. Never raises."""
    try:
        with _lock:
            for event in _events:
                if event["id"] == str(event_id):
                    merged = {**event, **fields,
                              "id": event["id"], "ts": event["ts"],
                              "updated_ts": time.time()}
                    event.update(_clean(merged))
                    return dict(event)
        return None
    except Exception:  # noqa: BLE001 — fail-open
        return None


def clear_for_tests() -> None:
    with _lock:
        _events.clear()


# Status-card API contract name (PR #266).
clear = clear_for_tests


# ---- instant catch: final tool result -----------------------------------

def observe_tool_result(name, result, audit_events=True,
                        scope=None) -> dict | None:
    """Catch a real tool failure the moment it lands. Decisions are
    not errors: needs-approval / held / refused / paused are
    skipped, exactly like sentinel hooks. ``audit_events=False``
    (temporary chat) suppresses fix bot like the audit log. A
    result already carrying a fix_bot event (shell retry outcome)
    is not double-recorded. Never raises."""
    try:
        if not audit_events or not isinstance(result, dict):
            return None
        if result.get("ok") is not False:
            return None
        if (result.get("held_for_review") or result.get("refused_by")
                or result.get("paused")):
            return None
        error = str(result.get("error") or result.get("output") or "")
        if result.get("approval_id") and "needs approval" in error:
            return None
        if isinstance(result.get("fix_bot"), dict) \
                and result["fix_bot"].get("id"):
            return None
        return record({
            "tool": str(name), "title": f"Tool failed: {name}",
            "step": "caught — waiting", "status": "waiting",
            "reason": WAITING_REASON, "scope": scope,
            "detail": error or f"tool {name} returned ok=False "
                               "without an error message"})
    except Exception:  # noqa: BLE001 — chat must never break
        return None


# ---- PowerShell compound mangling: detect, split, retry ------------------

_MANGLING = re.compile(
    r"was unexpected at this time|ParserError|Missing closing"
    r"|Missing expression after|Missing argument in parameter list"
    r"|The string is missing the terminator"
    r"|Unexpected token .* in expression or statement"
    # Approval #133: Unix command cmd/PowerShell me giri — ye bhi
    # mangling hai, plain command failure nahi.
    r"|is not recognized as an internal or external command"
    r"|is not recognized as the name of a cmdlet"
    r"|ExpectedExpression|An expression was expected after",
    re.IGNORECASE)


def is_shell_mangling(result) -> bool:
    """True when a shell result smells like quoting/compound
    mangling (cmd.exe choking on PowerShell, ParserError, …),
    not a plain command failure."""
    if not isinstance(result, dict) or result.get("ok") is not False:
        return False
    text = " ".join(str(result.get(k) or "")
                    for k in ("error", "output", "stderr"))
    return bool(_MANGLING.search(text))


def correct_quoting(piece: str) -> str:
    """Unescape stray \\" (and \\') a model spliced into a plain
    command — inside a PowerShell -Command argument they are
    literal backslash-quote and break the parse."""
    return str(piece or "").replace('\\"', '"').replace("\\'", "'")


def split_simple_commands(command: str) -> list[str]:
    """Split a compound command into simple commands on TOP-LEVEL
    ``;``, ``&&``, ``||`` and ``|`` only — separators inside
    quotes or ()/{} /[] nesting stay part of their piece."""
    text = str(command or "")
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    depth = 0
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "({[":
            depth += 1
            buf.append(ch)
        elif ch in ")}]":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch == ";":
            _push(parts, buf)
            buf = []
        elif depth == 0 and ch in "&|" and text[i:i + 2] in ("&&", "||"):
            _push(parts, buf)
            buf = []
            i += 1
        elif depth == 0 and ch == "|":
            _push(parts, buf)
            buf = []
        else:
            buf.append(ch)
        i += 1
    _push(parts, buf)
    return parts


def _push(parts: list[str], buf: list[str]) -> None:
    piece = "".join(buf).strip()
    if piece:
        parts.append(piece)


def retry_shell_mangling(settings, command, args, original,
                         scope=None) -> dict:
    """One retry round for a mangled compound command: split into
    simple commands, correct quoting, run each via PowerShell.
    Read-only pieces ONLY (see module safety rule). Returns the
    result to hand back — fixed (ok + fix_bot note), or the
    ORIGINAL result untouched apart from the fix_bot note.
    Never raises."""
    args = args or {}
    seed = {
        "tool": "shell", "title": "Shell command mangled — fixing",
        "step": "caught", "status": "caught", "scope": scope,
        "detail": str(original.get("error")
                      or original.get("output") or "")}
    # Temporary chat (audit suppressed): the retry may still run,
    # but no fix-bot event is kept — same rule as the audit log.
    event = _clean(seed) if audit.audit_suppressed() else record(seed)
    try:
        pieces = []
        # Approval #137: poora command normalize karke (nested
        # powershell -Command unwrap samet) agar read-only hai to
        # wahi ek piece chalega — pipeline todne se har piece ko
        # input hi nahi milta aur retry bekaar fail hoti hai.
        whole = shell_run.normalize_windows_command(
            correct_quoting(command), "powershell", windows=True)
        if whole["ok"] and guard.classify(shell_run.guard_text(
                {"command": whole["command"],
                 "shell": "powershell"})) == "read":
            pieces = [whole["command"]]
        for p in ([] if pieces else split_simple_commands(command)):
            # Retry piece bhi Unix ho sakti hai (head/grep) — pehle
            # PowerShell me translate, warna retry wahi error degi.
            normalized = shell_run.normalize_windows_command(
                correct_quoting(p), "powershell", windows=True)
            if not normalized["ok"]:
                return _finish(original, event, "could_not_fix",
                               normalized["error"])
            pieces.append(normalized["command"])
        if not pieces or len(pieces) > MAX_PIECES:
            return _finish(original, event, "could_not_fix",
                           f"{len(pieces)} simple commands "
                           f"(max {MAX_PIECES}) — not retried")
        for piece in pieces:
            risk = guard.classify(shell_run.guard_text(
                {"command": piece, "shell": "powershell"}))
            if risk != "read":
                return _finish(
                    original, event, "needs_approval",
                    f"retry piece is not read-only ({risk}) — "
                    "approval needed, nothing retried")
        update(event["id"], status="retrying", step="retry",
               progress_done=0, progress_total=len(pieces),
               detail=f"retrying {len(pieces)} simple command(s) "
                      "via PowerShell")
        outputs = []
        for i, piece in enumerate(pieces):
            # shell= names the shell for shell_run (argv-built,
            # guarded above) — not subprocess shell=True.
            r = shell_run.run(  # nosec B604
                settings, piece, cwd=args.get("cwd"),
                timeout_s=args.get("timeout_s"), shell="powershell")
            if not r.get("ok"):
                return _finish(
                    original, event, "could_not_fix",
                    "retry piece failed: "
                    + str(r.get("error") or r.get("output") or ""))
            if r.get("output"):
                outputs.append(str(r["output"]).rstrip("\n"))
            # Asal measured progress: har piece ke baad popup ko
            # done/total mile (fake % nahi, Teji 2026-12-18).
            update(event["id"], status="retrying",
                   step=f"retry piece {i + 1} of {len(pieces)} done",
                   progress_done=i + 1,
                   progress_total=len(pieces))
        fixed = {**original, "ok": True, "returncode": 0,
                 "output": "\n".join(outputs)}
        fixed.pop("error", None)
        return _finish(fixed, event, "fixed",
                       f"{len(pieces)} simple command(s) ran clean "
                       "via PowerShell")
    except Exception as e:  # noqa: BLE001 — fail-open to original
        return _finish(original, event, "could_not_fix",
                       f"fix bot retry error: {type(e).__name__}")


def _finish(result, event, status, detail) -> dict:
    updated = update(event["id"], status=status, step=status,
                     detail=detail) or event
    out = dict(result)
    out["fix_bot"] = {"id": updated["id"], "status": status,
                      "note": _scrub(detail, 200)}
    with contextlib.suppress(Exception):
        if status == "fixed":
            out["fix_bot_note"] = (
                "Fix bot: the compound command was mangled, so it "
                "was split into simple commands and retried via "
                "PowerShell — fixed.")
    return out
