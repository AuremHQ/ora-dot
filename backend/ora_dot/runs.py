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


class Run:
    """One chat turn: its stage, its stop state, its three latencies."""

    def __init__(self, message: str, conversation_id: str | None,
                 skill: str | None, actor: str):
        self.id = "run-" + uuid.uuid4().hex[:12]
        self.message = message
        self.conversation_id = conversation_id
        self.skill = skill
        self.actor = actor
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
        self.task: asyncio.Task | None = None
        self._lock = threading.Lock()

    def set_partial(self, text: str) -> None:
        """Record streamed text so far (house rule 4). Thread-safe;
        never blocks generation."""
        with self._lock:
            self.partial_reply = text or ""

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
            return True

    def mark_error(self, error: str) -> bool:
        with self._lock:
            if self.status in TERMINAL_STATUSES:
                return False
            self.error = error
            self.status = "error"
            self.stage = "error"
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
                "actions_count": self.actions_count,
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
               skill: str | None, actor: str) -> Run:
        run = Run(message, conversation_id, skill, actor)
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
