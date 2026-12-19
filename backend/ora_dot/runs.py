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
from datetime import UTC, datetime

from . import task_grants

TERMINAL_STATUSES = ("done", "cancelled", "error")

STAGE_LABELS = {
    "queued": "Queued",
    "reading": "Reading documents",
    "generating": "Generating",
    "verifying": "Checking the answer",
    "done": "Done",
    "cancelled": "Cancelled",
    "error": "Error",
}

# A cancelled run leaves this marker in the chat history instead of a
# reply. The partial output is never saved as a normal completed answer.
CANCELLED_MARKER = "Cancelled — this answer was stopped before it finished."

# G9 speed lane (2026-12-17 queue stall): a trivial ping ("hi", "?")
# queued behind a 7-minute task is worthless by the time it runs, and
# every repeat used to queue another run. Trivial queued runs expire
# after this long; real work never expires. Chat model/settings are
# untouched — this only stops dead pings from blocking the queue.
# Restored 2026-12-18 on top of the per-model slots (2b2d37b removed it
# by accident): "ahead" now counts only runs on the SAME model slot.
STALE_TRIVIAL_TTL_MS = 180_000
_TRIVIAL_WORDS = {"hi", "hlo", "hello", "hey", "ok", "?", "hii", "yo"}


def is_trivial_message(message: str) -> bool:
    """True for a bare ping with no task in it."""
    text = (message or "").strip().lower().strip("!. ")
    return text in _TRIVIAL_WORDS


def _normalize_message(message: str) -> str:
    return " ".join((message or "").strip().lower().split())


def _slot_key(run) -> str:
    """The generation slot a run waits on (same key as RunRegistry.slot)."""
    return (getattr(run, "model", None) or "").strip() or "__default__"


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
    return datetime.now(UTC).isoformat()


def _now_ms() -> float:
    return time.monotonic() * 1000.0


class Run:
    """One chat turn: its stage, its stop state, its three latencies."""

    def __init__(self, message: str, conversation_id: str | None,
                 skill: str | None, actor: str, persist: bool = True,
                 bot_id: str | None = None):
        self.id = "run-" + uuid.uuid4().hex[:12]
        self.message = message
        self.conversation_id = conversation_id
        self.skill = skill
        self.actor = actor
        # Phase 1 (bot roster): the bot this turn runs as ('main'
        # when None — the one assistant Dot has always been). The
        # agent loop resolves the bot dict from this id at run start.
        self.bot_id = bot_id
        # Sidebar v3 chunk 1: the speaking bot this turn's messages
        # are tagged with, and the message-id floor taken before it.
        self.tag_bot_id: str | None = None
        self.tag_floor = 0
        # Second chat window (Teji 2026-12-18): the model THIS turn
        # runs on, when the window picked one. None = the default
        # model, exactly as before. num_gpu rides with it: the
        # second window's fast model runs CPU-only (0) so Ollama
        # keeps it loaded NEXT TO the big main model instead of
        # evicting it (proven on Teji's PC 2026-12-18: GPU co-load
        # evicted Qwen4, CPU-only co-load kept both resident).
        self.model: str | None = None
        self.num_gpu: int | None = None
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
        # AR-1: set when an approved card woke this turn — the approval
        # as an action, so the claim guard counts it.
        self.resume_actions: list[dict] | None = None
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
        # G9: set by the registry so public() can report the real
        # queue position; deduped marks a repeat of a pending message.
        self._registry: RunRegistry | None = None
        self.deduped = False

    def note_first_chunk(self) -> None:
        """Stamp TTFT on the first streamed chunk of ANY kind —
        content or tool_calls. A tool-call first chunk used to leave
        TTFT unset until visible prose arrived after every tool
        round, so the number hid the tool time inside it."""
        with self._lock:
            if self.ttft_ms is None:
                self.ttft_ms = round(
                    _now_ms() - self.started_monotonic_ms, 1)
                self.first_token_at = _now_iso()

    def set_partial(self, text: str) -> None:
        """Record streamed text so far (house rule 4). Thread-safe;
        never blocks generation. The first non-empty text also stamps
        the time-to-first-token (lane A)."""
        with self._lock:
            self.partial_reply = text or ""
        if text:
            self.note_first_chunk()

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

    def trace_finish(self, index: int, ok: bool, error: str | None = None,
                     status: str | None = None) -> None:
        """Mark a traced call done or failed (failed keeps the plain
        error, truncated — never a result dump). status="missing"
        is a file that does not exist yet: quiet, with its note."""
        with self._lock:
            if 0 <= index < len(self.tool_trace):
                entry = self.tool_trace[index]
                entry["status"] = status or ("done" if ok else "failed")
                entry["error"] = ((error or "")[:200]
                                  if entry["status"] != "done" else None)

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
            task_grants.end(self.id)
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
            task_grants.end(self.id)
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
            task_grants.end(self.id)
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
        # G9: real queue position — active runs on the same model slot
        # created before this one. Computed live, never a stored guess.
        ahead = (self._registry.queue_ahead(self)
                 if self._registry is not None else 0)
        with self._lock:
            label = STAGE_LABELS.get(self.stage, self.stage)
            if self.stage == "queued" and ahead:
                label = f"Queued — {ahead} kaam aage hain"
            return {
                "run_id": self.id,
                "conversation_id": self.conversation_id,
                "bot_id": self.bot_id,
                "status": self.status,
                "stage": self.stage,
                "stage_label": label,
                "queue_ahead": ahead,
                "queue_position": (ahead + 1 if self.status in
                                   ("queued", "running") else None),
                "deduped": self.deduped,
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


# F-25: asyncio keeps only a weak reference to a running task, so a bare
# fire-and-forget ``create_task`` can be garbage-collected before it runs.
_BACKGROUND_TASKS: set = set()


def spawn_background(coro) -> "asyncio.Task":
    """create_task that keeps a strong reference until the task is done."""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


class RunRegistry:
    """All live runs, plus the per-model generation slots.

    One run generates per MODEL at a time (Ollama itself serves one
    request per loaded model by default). Two windows on DIFFERENT
    models generate in parallel — the second window's fast model
    runs CPU-only next to the big main model. Two runs on the SAME
    model still serialise: the second waits with stage "queued"
    until that model's slot frees. Stop while queued cancels the
    run before the agent loop ever starts.
    """

    _MAX_KEPT = 200

    def __init__(self):
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self._slots: dict[str, asyncio.Lock] = {}

    def queue_ahead(self, run: Run) -> int:
        """Active runs on the same model slot created before ``run`` —
        its real wait count. A run on another model runs in parallel
        and is not ahead."""
        key = _slot_key(run)
        with self._lock:
            ahead = 0
            for other in self._runs.values():
                if other is run:
                    break
                if _slot_key(other) != key:
                    continue
                if other.status in ("queued", "running") and not (
                        other.task is not None and other.task.done()):
                    ahead += 1
            return ahead

    def expire_stale(self) -> list[str]:
        """Cancel trivial pings queued past the TTL. Real work and
        anything already generating are never touched."""
        now = _now_ms()
        expired = []
        with self._lock:
            candidates = list(self._runs.values())
        for run in candidates:
            if (run.stage == "queued"
                    and run.status in ("queued", "running")
                    and is_trivial_message(run.message)
                    and now - run.started_monotonic_ms
                    > STALE_TRIVIAL_TTL_MS
                    and self.queue_ahead(run) > 0):
                run.stop_reason = "stale_expired"
                if run.task is not None and not run.task.done():
                    run.request_stop()
                    run.task.cancel()
                else:
                    run.mark_cancelled()
                expired.append(run.id)
        return expired

    def create(self, message: str, conversation_id: str | None,
               skill: str | None, actor: str, persist: bool = True,
               bot_id: str | None = None) -> Run:
        self.expire_stale()
        # G9 dedupe: the same pending message in the same
        # conversation is the same run, not a new queue entry.
        # start() refuses to execute it twice.
        with self._lock:
            for other in self._runs.values():
                if (other.status in ("queued", "running")
                        and other.conversation_id == conversation_id
                        and other.actor == actor
                        and _normalize_message(other.message)
                        == _normalize_message(message)
                        and not (other.task is not None
                                 and other.task.done())):
                    other.deduped = True
                    return other
        run = Run(message, conversation_id, skill, actor, persist=persist,
                  bot_id=bot_id)
        run._registry = self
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

    def slot(self, model: str | None = None) -> asyncio.Lock:
        """The generation lock for one model. Created lazily inside
        the event loop. Different models get different locks, so
        two windows on different models truly run at once; the same
        model serialises, matching Ollama's own per-model queue."""
        key = (model or "").strip() or "__default__"
        lock = self._slots.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._slots[key] = lock
        return lock

    def start(self, run: Run, coro) -> asyncio.Task:
        """Create the worker task and attach it, so a stop that lands in
        the same instant still finds the task to cancel."""
        with self._lock:
            if run.task is not None and not run.task.done():
                # G9 dedupe: this run is already executing — a repeat
                # POST must never start the same turn twice.
                coro.close()
                return run.task
            task = asyncio.create_task(coro)
            run.task = task
        if is_trivial_message(run.message):
            # G9: expire this ping if it is still queued at the TTL,
            # even when no new message arrives to trigger the sweep.
            async def _expire_later():
                await asyncio.sleep(STALE_TRIVIAL_TTL_MS / 1000.0)
                self.expire_stale()

            spawn_background(_expire_later())
        return task

    def active_runs(self) -> list[Run]:
        """Runs that are queued or running right now."""
        with self._lock:
            # A run whose task has ended is not active, whatever its
            # status field last said (a cancelled task may not get to
            # write "cancelled").
            return [r for r in self._runs.values()
                    if r.status in ("queued", "running")
                    and not (r.task is not None and r.task.done())]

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
