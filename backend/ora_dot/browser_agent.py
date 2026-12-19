"""Browser agent — a multi-step web task, one gated action at a time.

A run is a row in ``browser_agent_runs``: the task in plain words, a
status, the ordered steps taken, the pending approval (if any), and
the Done summary. Status is 'running', 'awaiting_approval',
'stopped', 'done', 'failed', or 'needs_user' (lane K, 5.4: the run
hit a CAPTCHA / login wall and stopped honestly for the user to take
over — never reported as done, never a fake pass). The loop is the
existing chat loop (``run_chat_async``) with the ``browser-agent`` skill, whose tools are
ONLY the browser tools. Reads run at once; a sensitive action
opens an approval card and the run PAUSES (status
``awaiting_approval``) until the user approves or rejects it. On
approve, the run resumes and the model re-calls the same tool — the
gate's ``find_executed`` replays the STORED successful result instead
of running twice (a failed execution is never replayed: it stays
retryable with a fresh approval). On reject, the run stops cleanly
with a plain message.

Secrets (a password the user types at run time) live ONLY in the
module-level ``_RUN_SECRETS`` dict, keyed by run id — never in the
database, never in the audit log, never in a step record. They are
dropped the moment the run reaches a terminal status. A step that
filled a credential records the selector only, never the value.
"""

import asyncio
import contextlib
import json
import re
import sqlite3
from datetime import UTC, datetime
from urllib.parse import quote_plus

from . import audit, browser, gates
from .agent import run_chat_async
from .config import Settings
from .database import Database
from .wall_detection import wall_message

# run id -> {secret name: value}, memory only. Cleared on terminal status.
_RUN_SECRETS: dict[int, dict[str, str]] = {}
# agent run id -> live chat run id, for Stop.
_LIVE_CHAT_RUN: dict[int, str] = {}

# Lane K (5.4): a run that stops at a CAPTCHA / login wall ends in
# 'needs_user' — a terminal status, like 'stopped', but honest about
# WHY: Dot hit a wall it cannot get through, and the user has to take
# over in the browser. It is never reported as 'done'.
TERMINAL_STATUSES = ("stopped", "done", "failed", "needs_user")
# G11: a hung model turn must not leave the run 'running' forever.
# One turn gets this long (a slow local model can take minutes);
# past it the run fails honestly and is retryable.
TURN_TIMEOUT_SECONDS = 600
# G11: a running run with no step activity for this long is shown
# as slow/stuck instead of a plain spinner.
STUCK_AFTER_SECONDS = 300
_URL_HOST_RE = re.compile(r"https?://([^/:\s]+)")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


_EXPLICIT_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_BARE_DOMAIN_RE = re.compile(
    r"\b((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|in|co|ai|app|gov|edu)"
    r"(?:/[^\s<>\"']*)?)", re.IGNORECASE)
# Words that carry no search meaning in a github/search request.
_FILLER_WORDS = {
    "search", "find", "look", "up", "google", "browse", "open", "go",
    "to", "visit", "on", "for", "a", "an", "the", "me", "please",
    "github", "repo", "repository", "name", "named", "called", "web",
    "online", "website", "site", "page",
}


def _clean_query(task: str) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", task or "")
    return " ".join(w for w in words if w.lower() not in _FILLER_WORDS)


def derive_start_url(task: str) -> str | None:
    """The page a run opens FIRST, derived deterministically from the
    task — before any model turn (Dec 13 video: the model emitted no
    browser_open call, so the browser sat on about:blank at Turn 0).

    Order: explicit URL in the task -> that URL; a github search ->
    github.com/search?q=<query>&type=repositories; a bare domain ->
    https://<domain>; a plain search request -> a search-engine query
    URL. None when nothing is derivable (e.g. "log in to my bank") —
    the model loop then drives as before. Navigation is a read
    (browser_open is not in gates.MUTATING_TOOLS), so this preserves
    the approval gates: click/fill/download still pause for approval.
    """
    text = (task or "").strip()
    if not text:
        return None
    m = _EXPLICIT_URL_RE.search(text)
    if m:
        return m.group(0).rstrip(".,;:!?)]}\"'")
    lower = text.lower()
    if "github" in lower:
        if ("create" in lower or "new" in lower) and "repo" in lower \
                and "search" not in lower and "find" not in lower:
            return "https://github.com/new"
        if any(w in lower for w in ("search", "find", "look", "repo")):
            query = _clean_query(text)
            if query:
                return ("https://github.com/search?q="
                        + quote_plus(query) + "&type=repositories")
        return "https://github.com/"
    m = _BARE_DOMAIN_RE.search(text)
    if m:
        return "https://" + m.group(1).rstrip(".,;:!?)]}\"'")
    if re.match(r"(?i)\s*(search|find|look\s+up|google|browse)\b", text):
        query = _clean_query(text)
        if query:
            # Phase 11: start at the search box, not a results URL —
            # the model types the query and presses Enter, visibly.
            return "https://duckduckgo.com/"
    return None


def _parse_iso(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _activity(row, steps: list) -> tuple[int, str, bool]:
    """(elapsed_seconds, last_activity_at, stuck) for a run row.
    Last activity is the newest step timestamp, else creation.
    Stuck = still running, no activity for STUCK_AFTER_SECONDS."""
    now = datetime.now(UTC)
    created = _parse_iso(row["created_at"]) or now
    finished = _parse_iso(row["finished_at"]) if row["finished_at"] else None
    elapsed = max(0, round(((finished or now) - created).total_seconds()))
    last = created
    for step in steps:
        at = _parse_iso((step or {}).get("at"))
        if at and at > last:
            last = at
    stuck = (row["status"] == "running"
             and (now - last).total_seconds() > STUCK_AFTER_SECONDS)
    return elapsed, last.isoformat(), stuck


def _progress_message(status: str, steps: list, start_url, detail: str) -> str:
    if status == "failed":
        return detail or "The run failed."
    if status == "needs_user":
        return detail or "Dot needs you to take over in the browser."
    if status == "awaiting_approval":
        return "Waiting for your approval."
    if status == "done":
        return "Done."
    if status == "stopped":
        return detail or "Stopped."
    if steps:
        return str(steps[-1].get("what") or "Working…")
    if start_url:
        return f"Opening {start_url} …"
    return "Starting…"


def _public(row) -> dict:
    """The run as the API and the UI see it: the Done-card fields are
    top-level (steps, seconds, approvals, confirmation, downloads,
    summary text, outstanding), not nested in a summary dict."""
    steps = json.loads(row["steps_json"] or "[]")
    summary = json.loads(row["summary_json"] or "{}")
    start_url = derive_start_url(row["task"])
    # current_url: the last real page a step landed on. about:blank
    # is NEVER presented as a working state (Dec 13 video).
    current_url = None
    for step in reversed(steps):
        url = str((step or {}).get("url") or "")
        if url.startswith(("http://", "https://")):
            current_url = url
            break
    status = row["status"]
    detail = row["detail"] or ""
    elapsed, last_activity_at, stuck = _activity(row, steps)
    # G5 handoff verification: 'done' is only verified when a real
    # browser step succeeded; the model's word alone is labelled.
    verified = any(s.get("ok") for s in steps)
    outstanding = list(summary.get("outstanding", []))
    if status == "done" and not verified and not any(
            "unverified" in str(o).lower() for o in outstanding):
        outstanding.append(
            "No successful browser step was recorded — "
            "this result is unverified.")
    message = _progress_message(status, steps, start_url, detail)
    if stuck:
        message = (f"Slow hai — {elapsed // 60} min se koi naya step "
                   "nahi aaya, run stuck lag raha hai. Stop karke "
                   "Retry kar sakte ho.")
    return {
        "id": row["id"],
        "task": row["task"],
        "conversation_id": row["conversation_id"],
        "status": row["status"],
        "driver": row["driver"],
        "pending_approval_id": row["pending_approval_id"],
        "steps": steps,
        "summary": summary.get("summary", ""),
        "confirmation": summary.get("confirmation", ""),
        "model_said": summary.get("model_said", {}),
        "downloads": summary.get("downloads", []),
        "outstanding": outstanding,
        "verified": verified,
        "elapsed_seconds": elapsed,
        "last_activity_at": last_activity_at,
        "stuck": stuck,
        "approvals_granted": summary.get("approvals_granted", 0),
        "approvals_denied": summary.get("approvals_denied", 0),
        "seconds": summary.get("seconds", 0),
        "detail": row["detail"],
        # Chat-card polling shape (contract): turn / current_url /
        # progress / error / retryable, alongside the existing fields.
        "start_url": start_url,
        "current_url": current_url,
        "turn": len(steps),
        "progress": {
            "turn": len(steps),
            "steps": len(steps),
            "status": status,
            "message": message,
            "stuck": stuck,
            "elapsed_seconds": elapsed,
        },
        "error": detail if status in ("failed", "needs_user") else "",
        "retryable": status in ("failed", "stopped", "needs_user"),
        # No per-run screenshot is stored; capture stays the existing
        # POST /api/browser/screenshot. Null, never a fake URL.
        "screenshot_url": None,
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
    }


def create_run(db: Database, task: str, driver: str = "playwright",
               conversation_id: str | None = None) -> dict:
    """Open a run row. Status 'running'; the caller drives the turns.
    ``conversation_id`` links a chat-started run to its chat thread."""
    db.execute(
        "INSERT INTO browser_agent_runs (task, conversation_id, status, "
        "driver, steps_json, summary_json, created_at) VALUES "
        "(?, ?, 'running', ?, '[]', '{}', ?)",
        (task, conversation_id, driver, _now_iso()),
    )
    row = db.query_one(
        "SELECT * FROM browser_agent_runs ORDER BY id DESC LIMIT 1")
    audit.log_event(db, actor="browser-agent", kind="browser-agent",
                    action="start", target=f"run {row['id']}",
                    detail=f"driver={driver}", status="ok")
    return _public(row)


def get_run(db: Database, run_id: int) -> dict | None:
    row = db.query_one(
        "SELECT * FROM browser_agent_runs WHERE id = ?", (run_id,))
    return _public(row) if row else None


def _must_run(db: Database, run_id: int) -> dict:
    """get_run for a run that was just read or written: it must exist."""
    run = get_run(db, run_id)
    if run is None:
        raise LookupError(f"browser agent run {run_id} vanished")
    return run


ACTIVE_LIMIT = 50


def active_runs(db: Database) -> list[dict]:
    """Runs that are not finished: the number behind the nav Browser
    badge. A run waiting for approval counts (it still needs the user).
    Only id / status / chat link leave here, never the task text."""
    rows = db.query(
        "SELECT id, status, conversation_id FROM browser_agent_runs "
        "ORDER BY id DESC LIMIT 500")
    live = [r for r in rows if r["status"] not in TERMINAL_STATUSES]
    return [{"id": r["id"], "status": r["status"],
             "conversation_id": r["conversation_id"]}
            for r in live[:ACTIVE_LIMIT]]


def list_runs(db: Database, limit: int = 20) -> list[dict]:
    rows = db.query(
        "SELECT * FROM browser_agent_runs ORDER BY id DESC LIMIT ?",
        (limit,))
    return [_public(r) for r in rows]


def _set_run(db: Database, run_id: int, **fields) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    db.execute(
        f"UPDATE browser_agent_runs SET {sets} WHERE id = ?",
        (*fields.values(), run_id),
    )


def _finish(db: Database, run_id: int, status: str, detail: str = "",
            summary: dict | None = None) -> None:
    # A run that ends stopped, failed, or at a wall must not leave its
    # approval card hanging: a rejected step is a plain stop, not a
    # lingering "waiting" card.
    if status in ("stopped", "failed", "needs_user"):
        row = db.query_one(
            "SELECT pending_approval_id FROM browser_agent_runs "
            "WHERE id = ?", (run_id,))
        pending_id = row["pending_approval_id"] if row else None
        if pending_id:
            # The stop still stands even if the reject fails.
            with contextlib.suppress(sqlite3.Error):
                gates.reject(db, pending_id)
    fields: dict = {"status": status, "detail": detail,
                    "finished_at": _now_iso(),
                    "pending_approval_id": None}
    if summary is not None:
        fields["summary_json"] = json.dumps(summary, default=str)
    _set_run(db, run_id, **fields)
    _RUN_SECRETS.pop(run_id, None)
    _LIVE_CHAT_RUN.pop(run_id, None)
    audit.log_event(db, actor="browser-agent", kind="browser-agent",
                    action=status, target=f"run {run_id}",
                    detail=detail[:500], status="ok")


def set_run_secret(run_id: int, name: str, value: str) -> None:
    """Hold a secret for this run only, in memory. The value is never
    stored in the database or the audit log."""
    _RUN_SECRETS.setdefault(run_id, {})[name] = value


def run_secrets(run_id: int) -> dict:
    return dict(_RUN_SECRETS.get(run_id, {}))


def _step_what(action: dict, result: dict) -> str:
    """One plain line for the step list — what happened, in words.
    P0: prefer the real element the driver observed (visible text /
    aria-label) over the raw CSS selector."""
    tool = action.get("tool", "")
    args = action.get("args") or {}
    element = (result or {}).get("element") or {}
    label = (str(element.get("text") or "").strip()
             or str(element.get("aria_label") or "").strip()
             or str(element.get("tag") or "").strip())
    if tool == "browser_open":
        return f"Opened {args.get('url', '')}"
    if tool == "browser_read":
        return "Read the open page"
    if tool == "browser_click":
        return f"Clicked {label or args.get('selector', '')}"
    if tool == "browser_fill":
        cred = " (login field)" if args.get("allow_credentials") else ""
        return f"Typed into {label or args.get('selector', '')}{cred}"
    if tool == "browser_download":
        return f"Downloaded {result.get('filename') or args.get('url', '')}"
    if tool == "browser_close":
        return "Closed the browser"
    return tool


def _sanitise_action(action: dict, turn: int) -> dict:
    """A step for the record: tool + plain words + args, but a
    credential fill keeps the selector only — the value never reaches
    the database."""
    args = dict(action.get("args") or {})
    if action.get("tool") == "browser_fill":
        args = {"selector": args.get("selector", ""),
                "credential": bool(args.get("allow_credentials"))}
    result = action.get("result") or {}
    # P0: a gated download's re-call after approval replays the
    # STORED result (find_executed returns result_ok rows with
    # result_json), so the filename comes back with it. The URL-name
    # fallback below only covers a result that never carried one.
    filename = str(result.get("filename", ""))[:200]
    if not filename and action.get("tool") == "browser_download" \
            and result.get("ok"):
        filename = (action.get("args") or {}).get("url", "") \
            .rstrip("/").rsplit("/", 1)[-1][:200]
    return {
        "turn": turn,
        "at": _now_iso(),
        "tool": action.get("tool", ""),
        "what": _step_what(action, result),
        "args": args,
        "ok": bool(result.get("ok")),
        "error": str(result.get("error", ""))[:300] if not result.get("ok") else "",
        "url": str(result.get("url", ""))[:500],
        "title": str(result.get("title", ""))[:200],
        "filename": filename,
    }


def _append_steps(db: Database, run_id: int, actions: list[dict]) -> None:
    row = db.query_one(
        "SELECT steps_json FROM browser_agent_runs WHERE id = ?",
        (run_id,))
    steps = json.loads(row["steps_json"] or "[]") if row else []
    base = len(steps)
    steps.extend(_sanitise_action(a, base + i + 1)
                 for i, a in enumerate(actions))
    _set_run(db, run_id, steps_json=json.dumps(steps, default=str))


def extract_domains(task: str, settings: Settings) -> list[str]:
    """Hosts named in the task, plus the demo portal's host when the
    task mentions it. These become the browser-use driver's
    allowed_domains for the run."""
    hosts = _URL_HOST_RE.findall(task or "")
    if settings.demo_base_url in (task or ""):
        host = settings.demo_base_url.split("://", 1)[-1].split("/", 1)[0]
        hosts.append(host)
    seen = []
    for h in hosts:
        if h not in seen:
            seen.append(h)
    return seen


def build_summary(db: Database, run_id: int, structured: dict | None,
                  reply: str, started_at: str) -> dict:
    """The Done card: steps, seconds, approvals, downloads,
    confirmation — all from the run's own records, never invented."""
    row = db.query_one(
        "SELECT * FROM browser_agent_runs WHERE id = ?", (run_id,))
    steps = json.loads(row["steps_json"] or "[]") if row else []
    gate_run_id = f"browser-agent-{run_id}"
    approvals = db.query(
        "SELECT status FROM approvals WHERE run_id = ?", (gate_run_id,))
    granted = sum(1 for a in approvals if a["status"] == "executed")
    denied = sum(1 for a in approvals if a["status"] == "rejected")
    downloads = [s["filename"] for s in steps
                 if s.get("tool") == "browser_download" and s.get("ok")
                 and s.get("filename")]
    try:
        started = datetime.fromisoformat(started_at)
        seconds = max(0, round((datetime.now(UTC) - started).total_seconds()))
    except ValueError:
        seconds = 0
    summary = {
        "verified": any(s.get("ok") for s in steps),
        "steps": len(steps),
        "seconds": seconds,
        "approvals_granted": granted,
        "approvals_denied": denied,
        "downloads": downloads,
        "confirmation": "",
        "summary": (structured or {}).get("summary", "") or reply or "",
        "outstanding": (structured or {}).get("outstanding", []) or [],
    }
    # A-11 (truthfulness fix, Nov 2026): the model-supplied
    # confirmation is only believed when it matches a value observed
    # in the run's own records (a step's title, URL, filename, or
    # plain-words line). Otherwise it is left empty and the model's
    # text is kept under "model said" — never presented as the site's
    # confirmation. Downloads stay derived from steps only, never
    # from the model's list.
    model_confirmation = str((structured or {}).get("confirmation", "") or "")
    observed = " ".join(
        str(s.get("what", "")) + " " + str(s.get("title", "")) + " "
        + str(s.get("url", "")) + " " + str(s.get("filename", ""))
        for s in steps)
    if model_confirmation:
        if model_confirmation in observed:
            summary["confirmation"] = model_confirmation
        else:
            summary["model_said"] = {"confirmation": model_confirmation}
    elif isinstance((structured or {}).get("model_said"), dict):
        # The chat guardrail already moved an unverified confirmation
        # here (verify_structured) — carry it through, still labelled
        # as the model's words, never as the site's confirmation.
        summary["model_said"] = dict((structured or {})["model_said"])
    return summary


async def drive_run(db: Database, settings: Settings, adapter,
                    run_id: int, first_message: str,
                    chat_run=None, bot_id: str | None = None) -> dict:
    """Drive turns until the run awaits approval, finishes, fails, or
    runs out of turns. Returns the updated run row."""
    row = db.query_one(
        "SELECT * FROM browser_agent_runs WHERE id = ?", (run_id,))
    if row is None:
        raise ValueError(f"browser-agent run {run_id} not found")
    if row["status"] in TERMINAL_STATUSES:
        return _public(row)
    if row["status"] == "awaiting_approval" and row["pending_approval_id"]:
        approval = gates.get_approval(db, row["pending_approval_id"])
        if approval is not None and approval["status"] == "rejected":
            _finish(db, run_id, "stopped",
                    "Stopped — the user rejected a step.")
            return _must_run(db, run_id)
    gate_run_id = f"browser-agent-{run_id}"
    cid = row["conversation_id"]
    started_at = row["created_at"]
    message = first_message
    try:
        # (b) Deterministic first navigation (Dec 13 video fix): a
        # fresh run opens its derived target BEFORE the first model
        # turn, so the page visibly works even while a slow local
        # model thinks — and a model that emits no browser_open call
        # can no longer leave the browser on about:blank at Turn 0.
        # Fresh = no steps yet and the drive message IS the task
        # (a resume passes an approval note, never re-navigates).
        # browser_open is a read (not in gates.MUTATING_TOOLS) and
        # open_page keeps the public-URL validation + audit event;
        # click/fill/download in the loop still pause for approval.
        existing_steps = json.loads(row["steps_json"] or "[]")
        start_url = derive_start_url(row["task"])
        if (not existing_steps and start_url
                and first_message.strip() == (row["task"] or "").strip()):
            result = await asyncio.to_thread(
                browser.open_page, db, settings, start_url)
            landed = str(result.get("url") or "")
            ok = bool(result.get("ok")) and landed.startswith(
                ("http://", "https://"))
            if not ok and result.get("ok"):
                result = {**result, "ok": False,
                          "error": "the browser stayed on a blank page"}
            _append_steps(db, run_id, [{
                "tool": "browser_open",
                "args": {"url": start_url},
                "result": result,
            }])
            if not ok:
                detail = (f"Could not open {start_url}: "
                          f"{result.get('error', 'navigation failed')}"
                          " — tap Retry to try again.")
                summary = build_summary(db, run_id, None, detail,
                                        started_at)
                summary["outstanding"] = [detail]
                _finish(db, run_id, "failed", detail, summary)
                return _must_run(db, run_id)
            wall = result.get("wall")
            if wall:
                detail = wall_message(wall, landed)
                summary = build_summary(db, run_id, None, detail,
                                        started_at)
                summary["outstanding"] = [detail]
                _finish(db, run_id, "needs_user", detail, summary)
                return _must_run(db, run_id)
            message = (
                first_message
                + f"\n\n[The browser is already open at {landed}"
                + (f" — title: {result.get('title')}"
                   if result.get("title") else "")
                + ". Use browser_read to see the page; do not reopen"
                  " the same page unless you need to.]")
        for _turn in range(settings.browser_agent_max_turns):
            current = db.query_one(
                "SELECT status FROM browser_agent_runs WHERE id = ?",
                (run_id,))
            if current is None or current["status"] in TERMINAL_STATUSES:
                break
            # Phase 5: the run drives its bot's own browser. The
            # bot comes from the caller (API-validated) or, on
            # resume, from the conversation row — never the model.
            run_bot_id = bot_id
            if not run_bot_id and cid:
                conv = db.query_one(
                    "SELECT bot_id FROM conversations WHERE id = ?",
                    (cid,))
                run_bot_id = conv["bot_id"] if conv is not None else None
            from . import bots as _bots

            run_bot = _bots.get_bot(db, run_bot_id) if run_bot_id else None
            gate = gates.Gate.chat(
                run_id=gate_run_id, conversation_id=cid,
                bot_id=(run_bot or {}).get("id"))
            if chat_run is not None:
                _LIVE_CHAT_RUN[run_id] = chat_run.id
            try:
                result = await asyncio.wait_for(
                    run_chat_async(
                        db, settings, adapter, message,
                        conversation_id=cid, skill_name="browser-agent",
                        actor="browser-agent", run=chat_run, gate=gate,
                        bot=run_bot),
                    timeout=TURN_TIMEOUT_SECONDS)
            except TimeoutError:
                detail = (f"Model turn timed out after "
                          f"{TURN_TIMEOUT_SECONDS}s — the run was "
                          "stuck, nothing more was tried. "
                          "Tap Retry to try again.")
                summary = build_summary(db, run_id, None, detail,
                                        started_at)
                summary["outstanding"] = [detail]
                _finish(db, run_id, "failed", detail, summary)
                return _must_run(db, run_id)
            cid = result["conversation_id"]
            if row["conversation_id"] is None:
                _set_run(db, run_id, conversation_id=cid)
            _append_steps(db, run_id, result.get("actions") or [])
            # Lane K (5.4): a CAPTCHA / login wall on any step just
            # taken ends the run as 'needs_user' — an honest hand-off,
            # never a fake pass. Checked before pending approvals: a
            # step proposed against a walled page is meaningless.
            wall = None
            wall_url = ""
            for action in result.get("actions") or []:
                found = (action.get("result") or {}).get("wall")
                if found:
                    wall = found
                    wall_url = str((action.get("result") or {}).get("url", ""))
                    break
            if wall:
                detail = wall_message(wall, wall_url)
                summary = build_summary(db, run_id,
                                        result.get("structured"),
                                        result.get("reply", ""), started_at)
                summary["outstanding"] = [detail] + list(
                    summary.get("outstanding") or [])
                _finish(db, run_id, "needs_user", detail, summary)
                return _must_run(db, run_id)
            pending = result.get("pending_approvals") or []
            if result.get("status") == "cancelled":
                _finish(db, run_id, "stopped",
                        "Stopped by the user.")
                return _must_run(db, run_id)
            if result.get("status") == "failed":
                _finish(db, run_id, "failed",
                        str(result.get("reply", "The model could not be reached."))[:500])
                return _must_run(db, run_id)
            if pending:
                _set_run(db, run_id, status="awaiting_approval",
                         pending_approval_id=pending[0]["id"])
                audit.log_event(
                    db, actor="browser-agent", kind="browser-agent",
                    action="awaiting_approval", target=f"run {run_id}",
                    detail=f"approval {pending[0]['id']}: "
                           f"{pending[0]['what'][:200]}", status="pending")
                return _must_run(db, run_id)
            # No tool calls this turn and nothing pending: the model
            # has nothing more to do — the task is done.
            if not result.get("actions"):
                summary = build_summary(db, run_id,
                                        result.get("structured"),
                                        result.get("reply", ""), started_at)
                _finish(db, run_id, "done", "", summary)
                return _must_run(db, run_id)
            message = ("Continue the task. If it is finished, say so "
                       "with the summary — do not repeat steps that "
                       "already worked.")
        else:
            _finish(db, run_id, "failed",
                    "Ran out of turns before the task finished — "
                    "nothing more was tried.")
            return _must_run(db, run_id)
    except Exception as e:  # noqa: BLE001 — a run must never die silently
        _finish(db, run_id, "failed", f"Run failed: {e}"[:500])
        return _must_run(db, run_id)
    return _must_run(db, run_id)


def stop_run(db: Database, run_id: int) -> dict | None:
    """Mark a run stopped. The caller also cancels the live chat run
    (see _LIVE_CHAT_RUN) when one is driving it."""
    row = get_run(db, run_id)
    if row is None:
        return None
    if row["status"] in TERMINAL_STATUSES:
        return row
    _finish(db, run_id, "stopped", "Stopped by the user.")
    return get_run(db, run_id)


def take_control(db: Database, run_id: int) -> dict | None:
    """Lane K (5.3): the user takes over the browser mid-task. The
    run stops — Dot will not touch the page again — but the browser
    itself stays OPEN (headed when the user is watching) so the user
    can click and type themselves. The detail says exactly that, so
    the UI never implies Dot is still driving."""
    row = get_run(db, run_id)
    if row is None:
        return None
    if row["status"] in TERMINAL_STATUSES:
        return row
    _finish(db, run_id, "stopped",
            "You took control — the run stopped and the browser stays "
            "open for you. Dot will not touch the page again.")
    audit.log_event(db, actor="user", kind="browser-agent",
                    action="take-control", target=f"run {run_id}",
                    detail="user took over the browser mid-task",
                    status="ok")
    return get_run(db, run_id)
