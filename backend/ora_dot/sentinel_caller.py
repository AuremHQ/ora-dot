"""Sentinel S1 caller — the missing link that invokes the producer.

Producer (sentinel_producer.run_sentinel_once) existed with zero
callers: detection filled waiting jobs, Fixed stayed 0. This module
is the caller, two triggers, one chain:

- auto: background loop (main lifespan) when
  ORA_DOT_SENTINEL_AUTOFIX=1 (new flag, default OFF per house
  rule; deploy lane turns it on). Poll -> sweep.
- manual: owner-only POST /api/sentinel/run-once. The owner's own
  click is the approval, so it runs even with the flag off.

Gates, in order, before any model call: trigger valid -> auto
needs enabled -> single-flight (a second tick while one runs
answers "busy", never a parallel fix) -> paused sentinel claims
nothing. Then run_sentinel_once owns claim/blacklist/secret-scan/
RED->GREEN/minimal-diff/max-2-attempts/draft-only. This caller
never merges, never widens scope, and never raises into the loop:
a runner failure is a scrubbed {"status": "error"} result.

Sweep bounds: at most max_jobs jobs per sweep (default 6, the
backlog size Teji saw), stops at no_job/paused/disabled/busy/
error, and stops after a retryable "waiting" result — the same
job is oldest, so continuing would burn its attempt 2 in the same
sweep (and a down model would burn every job's attempts). Next
poll retries it.
"""

import asyncio
import contextlib
import threading
from pathlib import Path

from .sentinel_fix import SentinelFixer, _clean
from .sentinel_producer import ModelProducer, run_sentinel_once

DEFAULT_MAX_JOBS = 6
_STOP_STATUSES = {"no_job", "paused", "disabled", "busy", "error",
                  "waiting", "deferred"}
_LOOP_TASK = None


class SentinelCaller:
    """fixer/producer/github_client are the real parts in
    production (build_caller); tests inject fakes or a fake
    runner with run_sentinel_once's shape."""

    def __init__(self, fixer, producer, github_client=None,
                 enabled=False, runner=None):
        self.fixer = fixer
        self.producer = producer
        self.github_client = github_client
        self.enabled = bool(enabled)
        self._runner = runner or run_sentinel_once
        self._flight = threading.Lock()

    def _paused(self):
        digest = getattr(self.fixer, "digest", None)
        if not callable(digest):
            return False
        try:
            d = digest()
            # Core digest nests it: budget.paused (top-level in
            # older shapes) — check both, claim gate is backstop.
            return bool(d.get("paused")
                        or (d.get("budget") or {}).get("paused"))
        except Exception:  # noqa: BLE001 — claim gate still applies
            return False

    def tick(self, trigger="manual"):
        """One job, whole chain. Never raises."""
        if trigger not in ("auto", "manual"):
            return {"status": "error",
                    "reason": f"unknown trigger {trigger!r}"}
        if trigger == "auto" and not self.enabled:
            return {"status": "disabled",
                    "reason": "ORA_DOT_SENTINEL_AUTOFIX off hai; "
                              "owner run-once se chala sakta hai"}
        if not self._flight.acquire(blocking=False):
            return {"status": "busy",
                    "reason": "ek fix pehle se chal raha hai"}
        try:
            if self._paused():
                return {"status": "paused",
                        "reason": "sentinel paused hai — kuch claim "
                                  "nahi kiya"}
            result = self._runner(
                self.fixer, self.producer,
                github_client=self.github_client,
                worker_id=f"sentinel-caller-{trigger}")
            if not isinstance(result, dict) or "status" not in result:
                return {"status": "error",
                        "reason": "producer ne status nahi diya"}
            return {**result, "trigger": trigger}
        except Exception as exc:  # noqa: BLE001 — loop must survive
            return {"status": "error", "trigger": trigger,
                    "reason": _clean(exc, 300)}
        finally:
            self._flight.release()

    def sweep(self, trigger="manual", max_jobs=DEFAULT_MAX_JOBS):
        """Bounded backlog drain: tick until stop status or cap.
        The background loop passes trigger="auto" (flag-gated);
        a direct sweep call is an owner's manual drain."""
        max_jobs = max(1, min(int(max_jobs), 50))
        results = []
        while len(results) < max_jobs:
            result = self.tick(trigger=trigger)
            if result["status"] in ("no_job", "paused", "disabled",
                                    "busy", "deferred"):
                return {"processed": len(results), "results": results,
                        "stopped": result["status"], "capped": False}
            results.append(result)
            if result["status"] in _STOP_STATUSES:
                return {"processed": len(results), "results": results,
                        "stopped": result["status"], "capped": False}
        return {"processed": len(results), "results": results,
                "stopped": "cap", "capped": True}


def build_caller(settings, db=None, repo_root=None):
    """Real parts: fixer on settings.data_dir + this repo, model
    producer on the owner's settings model (choice untouched),
    GitHub draft client (vault PAT; no token -> draft artifact +
    exact blocker from the producer, never a crash)."""
    from .sentinel_github import SentinelGitHub
    from .sentinel_hooks import _AuditAdapter

    repo = (Path(repo_root) if repo_root
            else Path(__file__).resolve().parents[2])
    audit_log = _AuditAdapter(db)
    return SentinelCaller(
        fixer=SentinelFixer(settings.data_dir, repo,
                            audit_log=audit_log),
        producer=ModelProducer.from_settings(settings),
        github_client=SentinelGitHub(settings, db,
                                     audit_log=audit_log),
        enabled=bool(getattr(settings, "sentinel_autofix_enabled",
                             False)))


def get_or_create_caller(app):
    """One caller per app (app.state.sentinel_caller; tests and
    the API inject there). Chat queue-busy signal har baar
    wire hota hai: app.state.runs.any_running() producer ke
    idle gate tak — queue busy ho to Sentinel claim hi nahi
    karta, attempt burn nahi hota."""
    caller = getattr(app.state, "sentinel_caller", None)
    if caller is None:
        caller = build_caller(app.state.settings,
                              db=getattr(app.state, "db", None))
        app.state.sentinel_caller = caller
    runs = getattr(app.state, "runs", None)
    producer = getattr(caller, "producer", None)
    if runs is not None and producer is not None and \
            callable(getattr(runs, "any_running", None)):
        producer.busy_check = runs.any_running
    return caller


async def sentinel_caller_loop(app, poll_seconds=300):
    """Poll -> sweep in a thread (model + pytest are blocking).
    Never raises: a failed sweep retries next poll."""
    while True:
        # A failed sweep retries next poll; CancelledError is a
        # BaseException, so suppress(Exception) never eats it.
        with contextlib.suppress(Exception):
            caller = get_or_create_caller(app)
            await asyncio.to_thread(caller.sweep, trigger="auto")
        await asyncio.sleep(max(0.01, float(poll_seconds)))


def start_sentinel_caller_loop(app, poll_seconds=300):
    """Start once per process; a second caller shares the task
    (same guard as scheduler.start_scheduler_loop)."""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return _LOOP_TASK
    _LOOP_TASK = asyncio.create_task(
        sentinel_caller_loop(app, poll_seconds=poll_seconds))
    return _LOOP_TASK


def stop_sentinel_caller_loop(task) -> None:
    global _LOOP_TASK
    if task is not None:
        task.cancel()
    if _LOOP_TASK is task:
        _LOOP_TASK = None
