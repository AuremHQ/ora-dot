"""Chat runs — one identifiable run per chat turn, with real stages and Stop.

A run is created when POST /api/chat arrives and executes as one asyncio
task. The UI polls the run to show its real stage — Queued, Reading
documents, Generating, Done — and to offer Stop. No fake progress
percentage is ever shown: if Dot does not know the stage, the stage name
is all the UI gets.

Stop contract (Teji, Nov 23):
- Stop targets ONLY that run. A second Stop is a no-op, never an error.
- If the run already completed, Stop does NOT retroactively cancel it.
- Stop tries to close the in-flight Ollama request (the asyncio task is
  cancelled, which closes the httpx connection). The shared Ollama
  service and the model are never stopped or unloaded.
- A cancelled run's partial output is never saved as a completed answer.
- Three latencies are measured separately, never blended:
  (a) UI acknowledged Stop, (b) Dot's worker became free,
  (c) the upstream Ollama connection actually closed.
"""

import asyncio
import threading
import time
import uuid
from datetime import datetime, timezone

TERMINAL_STATUSES = ("done", "cancelled", "error")

STAGE_LABELS = {
    "queued": "Queued",
    "reading": "Reading documents",
    "generating": "Generating",
    "done": "Done",
    "cancelled": "Cancelled",
    "error": "Error",
}

# A cancelled run leaves this marker in the chat history instead of a
# reply. The partial output is never saved as a normal completed answer.
CANCELLED_MARKER = "Cancelled — this answer was stopped before it finished."


def summarize_actions(actions: list[dict] | None) -> dict:
    """What actually ran in one turn (v2 item 15.7 — tool-calling
    honesty). Built ONLY from executed tool results, never from the
    reply text: a tool the model did not actually call is never shown
    as performed.

    - "ran": tools whose call returned ok:true (they really executed).
    - "waiting_approval": tools that opened an approval card (they
      have NOT run yet — the user has not approved them).
    - "failed": tools that returned ok:false without an approval
      (they ran and failed, or were refused).
    - "tool_call_mode": "ollama-tool-calls" when Ollama's reply
      carried tool calls, "prose-only" when the model answered in
      text with no tool call at all. Dot never parses a tool call out
      of prose, so an empty actions list means no tool ran — whatever
      the reply claims.
    """
    ran: list[str] = []
    waiting: list[str] = []
    failed: list[str] = []
    for a in actions or []:
        if not isinstance(a, dict):
            continue
        tool = str(a.get("tool", ""))
        result = a.get("result") or {}
        if not isinstance(result, dict):
            failed.append(tool)
        elif result.get("approval"):
            waiting.append(tool)
        elif result.get("ok"):
            ran.append(tool)
        else:
            failed.append(tool)
    return {
        "ran": ran,
        "waiting_approval": waiting,
        "failed": failed,
        "tool_call_mode": ("ollama-tool-calls" if actions else "prose-only"),
    }


class RunCancelled(Exception):
    """Raised inside the agent loop when the user stopped this run."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ms() -> float:
    return time.monotonic() * 1000.0


# --- X1: durable job model (contract §9) ------------------------------
# A job is one unit of durable work: created queued, started to
# running, then done / failed / held. The state machine is
# JOB_TRANSITIONS — anything outside it raises ValueError, so a job
# can never jump queued -> done or escape a terminal state. Retries
# are capped: fail_job bumps attempts, and attempts > max_retries
# lands the job in "failed" (terminal) instead of re-queueing it
# forever. The same kind + idempotency key always returns the same
# job — a retried submission never creates a duplicate row.

JOB_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "held"},
    "running": {"done", "failed", "held", "queued"},
    "held": {"queued"},
    "done": set(),
    "failed": set(),
}

_JOB_STATUSES = set(JOB_TRANSITIONS)


def _job_from_row(row) -> dict:
    import json as _json

    job = dict(row)
    try:
        job["payload"] = _json.loads(job.get("payload_json") or "{}")
    except (ValueError, TypeError):
        job["payload"] = {}
    result_json = job.get("result_json")
    if result_json is None:
        job["result"] = None
    else:
        try:
            job["result"] = _json.loads(result_json)
        except (ValueError, TypeError):
            job["result"] = None
    job.pop("payload_json", None)
    job.pop("result_json", None)
    return job


class JobStore:
    """Durable jobs in the SQLite queue (WAL mode)."""

    def __init__(self, db):
        self.db = db

    # -- create / read -------------------------------------------------
    def create_job(self, kind, payload=None, idempotency_key=None,
                   max_retries: int = 3) -> dict:
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("kind must be a non-empty string")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int):
            raise TypeError("max_retries must be an integer")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        if payload is not None and not isinstance(payload, dict):
            raise TypeError("payload must be a dict or None")
        if (idempotency_key is not None
                and not isinstance(idempotency_key, str)):
            raise TypeError("idempotency_key must be a string or None")
        if idempotency_key is not None:
            existing = self.db.query_one(
                "SELECT * FROM jobs WHERE kind = ? AND idempotency_key = ?",
                (kind, idempotency_key),
            )
            if existing is not None:
                return _job_from_row(existing)
        import json as _json

        now = _now_iso()
        cur = self.db.execute(
            "INSERT INTO jobs (kind, payload_json, idempotency_key,"
            " status, attempts, max_retries, result_json, error,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, 'queued', 0, ?, NULL, '', ?, ?)",
            (kind, _json.dumps(payload or {}, ensure_ascii=False),
             idempotency_key, max_retries, now, now),
        )
        return self.get_job(cur.lastrowid)

    def get_job(self, job_id) -> dict | None:
        if isinstance(job_id, bool) or not isinstance(job_id, int):
            return None
        try:
            row = self.db.query_one("SELECT * FROM jobs WHERE id = ?",
                                    (job_id,))
        except OverflowError:
            # An id too large for SQLite's 64-bit INTEGER is
            # "not found", never a crash.
            return None
        return _job_from_row(row) if row is not None else None

    def list_jobs(self, status: str | None = None) -> list[dict]:
        if status is None:
            rows = self.db.query("SELECT * FROM jobs ORDER BY id")
        else:
            rows = self.db.query(
                "SELECT * FROM jobs WHERE status = ? ORDER BY id",
                (status,))
        return [_job_from_row(r) for r in rows]

    # -- transitions ----------------------------------------------------
    def _transition(self, job_id, target: str, **updates) -> dict:
        job = self.get_job(job_id)
        if job is None:
            raise ValueError(f"job {job_id} not found")
        if target not in JOB_TRANSITIONS.get(job["status"], set()):
            raise ValueError(
                f"illegal job transition: {job['status']} -> {target}")
        return self._update(job, target, **updates)

    def _update(self, job: dict, status: str, **updates) -> dict:
        import json as _json

        sets = ["status = ?", "updated_at = ?"]
        params: list = [status, _now_iso()]
        if "result" in updates:
            sets.append("result_json = ?")
            params.append(
                None if updates["result"] is None
                else _json.dumps(updates["result"], ensure_ascii=False))
        if "error" in updates:
            sets.append("error = ?")
            params.append(str(updates["error"] or ""))
        if "attempts" in updates:
            sets.append("attempts = ?")
            params.append(int(updates["attempts"]))
        params.append(job["id"])
        self.db.execute(
            f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?",
            tuple(params),
        )
        return self.get_job(job["id"])

    def start_job(self, job_id) -> dict:
        return self._transition(job_id, "running")

    def complete_job(self, job_id, result=None) -> dict:
        return self._transition(job_id, "done", result=result)

    def fail_job(self, job_id, error=None) -> dict:
        # A job only fails while it is running — failing a queued,
        # held or terminal job is an illegal transition.
        job = self.get_job(job_id)
        if job is None:
            raise ValueError(f"job {job_id} not found")
        if job["status"] != "running":
            raise ValueError(
                f"illegal job transition: {job['status']} -> failed")
        attempts = int(job["attempts"]) + 1
        target = "failed" if attempts > int(job["max_retries"]) else "queued"
        return self._update(job, target, attempts=attempts,
                            error=error or "")

    def hold_job(self, job_id) -> dict:
        return self._transition(job_id, "held")

    def release_job(self, job_id) -> dict:
        return self._transition(job_id, "queued")


class Run:
    """One chat turn: its stage, its stop state, its three latencies."""

    def __init__(self, message: str, conversation_id: str | None,
                 skill: str | None, actor: str, persist: bool = True):
        self.id = "run-" + uuid.uuid4().hex[:12]
        self.message = message
        self.conversation_id = conversation_id
        self.skill = skill
        self.actor = actor
        # persist=False is a temporary (incognito) chat: the turn runs
        # but nothing is stored (no conversation, no messages, no
        # audit events for the turn).
        self.persist = persist
        self.status = "queued"  # queued | running | done | cancelled | error
        self.stage = "queued"  # queued | reading | generating | done
        self.created_at = _now_iso()
        self.stage_at: dict[str, str] = {"queued": self.created_at}
        self.result: dict | None = None
        self.error: str | None = None
        self.cancel_requested = False
        self.stop_requested_at_ms: float | None = None
        self.stop_ack_ms: float | None = None  # (a) Stop acknowledged
        self.worker_free_ms: float | None = None  # (b) worker free
        self.upstream_closed_ms: float | None = None  # (c) Ollama conn closed
        self.stop_reason: str | None = None
        self.stop_calls = 0
        self.actions_count = 0
        self.user_message_saved = False
        # House rule 4 (fast replies): the text streamed so far in
        # this turn. The agent loop updates it as chunks arrive, and
        # the UI polls it — the user sees the answer forming instead
        # of waiting for the whole turn. Empty until the first chunk.
        self.partial_reply = ""
        # Lane A (10.1 TTFT): time-to-first-token, measured from the
        # run's creation (POST /api/chat accepted) to the first
        # streamed chunk. None until the first token arrives — a
        # non-streaming adapter never sets it, and the UI then shows
        # only the full-reply time. total_ms is set when the run
        # reaches a terminal state. Both are real measurements, never
        # estimates.
        self.started_monotonic_ms = _now_ms()
        self.ttft_ms: float | None = None
        self.total_ms: float | None = None
        self.first_token_at: str | None = None
        # Lane A (3.7): the context usage of this turn's prompt
        # (estimate — see context.py), set by the agent loop.
        self.context_usage: dict | None = None
        # Lane A (3.2): the turns this turn dropped from the prompt,
        # set by the agent loop; the API layer summarises them in the
        # background after the run finishes.
        self.dropped_history: list[dict] = []
        # Part E spec 18: the tool-call trace for this turn — one
        # entry per call ({tool, label, status, error}), in order.
        # The UI shows them live under the streaming reply and as a
        # collapsed receipt when the turn is done. Entries are plain
        # verb + target lines; raw args never leave the server.
        self.tool_trace: list[dict] = []
        self.task: asyncio.Task | None = None
        self._lock = threading.Lock()

    def set_partial(self, text: str) -> None:
        """Record streamed text so far (house rule 4). Thread-safe;
        never blocks generation. The first non-empty text also stamps
        the time-to-first-token (lane A)."""
        with self._lock:
            self.partial_reply = text or ""
            if self.ttft_ms is None and (text or ""):
                self.ttft_ms = round(_now_ms() - self.started_monotonic_ms, 1)
                self.first_token_at = _now_iso()

    # -- tool-call trace (Part E spec 18) --------------------------------
    def trace_start(self, tool: str, label: str) -> int:
        """Record a tool call starting. Returns its index, for
        trace_finish. Thread-safe; never blocks the agent loop."""
        with self._lock:
            self.tool_trace.append({
                "tool": tool,
                "label": label,
                "status": "running",
                "error": None,
            })
            return len(self.tool_trace) - 1

    def trace_finish(self, index: int, ok: bool, error: str | None = None) -> None:
        """Mark a traced call done or failed (failed keeps the plain
        error, truncated — never a result dump)."""
        with self._lock:
            if 0 <= index < len(self.tool_trace):
                entry = self.tool_trace[index]
                entry["status"] = "done" if ok else "failed"
                entry["error"] = (error or "")[:200] if not ok else None

    # -- stage ------------------------------------------------------------
    def set_stage(self, stage: str) -> None:
        with self._lock:
            if self.status in TERMINAL_STATUSES:
                return
            if self.stage == stage:
                return
            self.stage = stage
            self.stage_at[stage] = _now_iso()

    # -- stop -------------------------------------------------------------
    def request_stop(self) -> str:
        """Idempotent. Returns the reason: requested / already_requested /
        already_cancelled / already_completed / already_error."""
        with self._lock:
            self.stop_calls += 1
            if self.status == "done":
                return "already_completed"
            if self.status == "cancelled":
                return "already_cancelled"
            if self.status == "error":
                return "already_error"
            if self.cancel_requested:
                return "already_requested"
            self.cancel_requested = True
            self.stop_requested_at_ms = _now_ms()
            return "requested"

    def note_upstream_closed(self) -> None:
        """The in-flight Ollama connection was closed. Only meaningful
        when a stop was requested while a model call was in flight."""
        with self._lock:
            if self.stop_requested_at_ms is None:
                return
            if self.upstream_closed_ms is None:
                self.upstream_closed_ms = _now_ms() - self.stop_requested_at_ms

    # -- terminal states ----------------------------------------------------
    def mark_done(self, result: dict) -> bool:
        with self._lock:
            if self.status in TERMINAL_STATUSES:
                return False
            # What actually ran, from the executed tool results only —
            # attached to the result so the UI renders it, never a
            # count of what the reply claims.
            if isinstance(result, dict):
                result["ran"] = summarize_actions(result.get("actions"))
            self.result = result
            self.status = "done"
            self.stage = "done"
            self.stage_at["done"] = _now_iso()
            if self.total_ms is None:
                self.total_ms = round(_now_ms() - self.started_monotonic_ms, 1)
            return True

    def mark_error(self, error: str) -> bool:
        with self._lock:
            if self.status in TERMINAL_STATUSES:
                return False
            self.error = error
            self.status = "error"
            self.stage = "error"
            if self.total_ms is None:
                self.total_ms = round(_now_ms() - self.started_monotonic_ms, 1)
            return True

    def mark_cancelled(self) -> bool:
        """False when the run already reached a terminal state (e.g. it
        completed before the stop landed) — a completed run is never
        retroactively marked cancelled."""
        with self._lock:
            if self.status in TERMINAL_STATUSES:
                return False
            self.status = "cancelled"
            self.stage = "cancelled"
            self.stage_at["cancelled"] = _now_iso()
            if self.total_ms is None:
                self.total_ms = round(_now_ms() - self.started_monotonic_ms, 1)
            if self.stop_requested_at_ms is not None:
                self.worker_free_ms = _now_ms() - self.stop_requested_at_ms
            return True

    def note_worker_free(self) -> None:
        """The worker task finished after a stop. Only meaningful when
        a stop was requested; mark_cancelled already records it."""
        with self._lock:
            if self.stop_requested_at_ms is not None and self.worker_free_ms is None:
                self.worker_free_ms = _now_ms() - self.stop_requested_at_ms

    # -- API shape ----------------------------------------------------------
    def public(self) -> dict:
        with self._lock:
            return {
                "run_id": self.id,
                "conversation_id": self.conversation_id,
                "status": self.status,
                "stage": self.stage,
                "stage_label": STAGE_LABELS.get(self.stage, self.stage),
                "created_at": self.created_at,
                "stage_at": dict(self.stage_at),
                "result": self.result,
                "error": self.error,
                "partial_reply": self.partial_reply,
                # Lane A (10.1): real measured latencies, ms.
                "ttft_ms": self.ttft_ms,
                "total_ms": self.total_ms,
                "first_token_at": self.first_token_at,
                "context_usage": self.context_usage,
                "actions_count": self.actions_count,
                # Part E spec 18: the tool-call trace so far.
                "tool_trace": [dict(e) for e in self.tool_trace],
                "stop_ack_ms": self.stop_ack_ms,
                "worker_free_ms": self.worker_free_ms,
                "upstream_closed_ms": self.upstream_closed_ms,
                "stop_reason": self.stop_reason,
                "stop_calls": self.stop_calls,
            }


class RunRegistry:
    """All live runs, plus the one-active-run slot.

    Only one run generates at a time — one active model, no parallel
    generations fighting over the GPU. A second chat waits with stage
    "queued" until the slot frees. Stop while queued cancels the run
    before the agent loop ever starts.
    """

    _MAX_KEPT = 200

    def __init__(self):
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self._slot: asyncio.Lock | None = None

    def create(self, message: str, conversation_id: str | None,
               skill: str | None, actor: str, persist: bool = True) -> Run:
        run = Run(message, conversation_id, skill, actor, persist=persist)
        with self._lock:
            self._runs[run.id] = run
            # Keep the registry bounded: drop old terminal runs first.
            if len(self._runs) > self._MAX_KEPT:
                for rid in list(self._runs):
                    if self._runs[rid].status in TERMINAL_STATUSES:
                        del self._runs[rid]
                    if len(self._runs) <= self._MAX_KEPT:
                        break
        return run

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            return self._runs.get(run_id)

    def any_running(self) -> bool:
        """True while any run is queued or running — the GPU-busy
        signal for the UI indicator (lane A, 10.9). A run that
        finished, errored or was cancelled does not count."""
        with self._lock:
            return any(r.status in ("queued", "running")
                       for r in self._runs.values())

    def slot(self) -> asyncio.Lock:
        """The one-active-run lock. Created lazily inside the event loop."""
        if self._slot is None:
            self._slot = asyncio.Lock()
        return self._slot

    def start(self, run: Run, coro) -> asyncio.Task:
        """Create the worker task and attach it, so a stop that lands in
        the same instant still finds the task to cancel."""
        with self._lock:
            task = asyncio.create_task(coro)
            run.task = task
            return task

    def request_stop(self, run_id: str) -> tuple[Run | None, str]:
        """Idempotent stop. Only the first 'requested' cancels the task;
        later calls are no-ops that report the run's real state."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return None, "not_found"
            reason = run.request_stop()
            run.stop_reason = reason
            if reason == "requested" and run.task is not None:
                run.task.cancel()
            return run, reason
