"""Offline auto-resume (Teji, 2026-12-17): "offline ho jaye to bots
online aate hi khud wahi kaam resume kare jahan ruke the, bina user
ke kahe."

Chain: kaam ruka (Ollama down / PC restart / crash) -> persistent
queue (data_dir JSON, atomic write) -> online detect (Ollama health
poll, scheduler-loop pattern) -> auto-resume wahi checkpoint se,
ek-ek karke (GPU single) -> result wapas usi chat me.

Walls:
* Approval gate bypass NAHI — approval wala step queue me blocked
  rehta hai; resume ke dauraan card khule to kaam card + approval
  resume (AR-1) ke paas chala jata hai, queue dobara nahi chalati.
* Ho chuke steps checkpoint me naam se likhe jate hain aur resume
  note model ko unhe dobara karne se rokta hai (goal runner ke
  external_done wali hi soch, chat turns ke liye).
* Max 3 attempts, phir failed — hamesha ke liye loop nahi.
* Duplicate online events / startup race par ek hi resume: drain
  guard + claim atomic hai.
* Queue me secret nahi: task/checkpoint/error mask hokar likhe jate
  hain (guard.mask_secrets). Temporary (incognito) aur member-scope
  runs queue me jate hi nahi — resume owner-scope me hota hai, isliye
  member ka kaam yahan rakhna leak hota.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from . import guard

MAX_ATTEMPTS = 3
POLL_SECONDS = 2.0
# Gap3 (2026-12-17): queued item 24h se zyada atka rahe (attempt 0,
# approval-blocked, ya drain kabhi chala hi nahi) to chupchaap
# hamesha queue me nahi padega — reason likh kar expire hoga.
# Ek din purana kaam achanak resume hona bhi galat hai.
STALE_AFTER_S = 24 * 3600
_RETRY_DELAY_S = 5.0
_KEEP_TERMINAL = 50
_STATUSES = ("queued", "running", "done", "failed")
_OFFLINE_KINDS = ("ollama_down", "model_timeout")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _mask(settings, text) -> str:
    return guard.mask_secrets(settings, str(text or ""))


def _is_stale(item: dict, now: float) -> bool:
    """Queued item created_at se STALE_AFTER_S purana hai? Date
    parse na ho to stale NAHI (galti se kaam expire nahi karna)."""
    try:
        created = datetime.fromisoformat(
            str(item.get("created_at") or ""))
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return now - created.timestamp() > STALE_AFTER_S


class ResumeQueue:
    """Persistent resume queue — ek JSON file, atomic write.

    Har operation disk se fresh padhta hai, isliye restart ke baad
    nayi instance ko wahi kaam milta hai jo crash se pehle tha.
    """

    def __init__(self, path, settings=None,
                 retry_delay_s: float = _RETRY_DELAY_S):
        self.path = Path(path)
        self.settings = settings
        self.retry_delay_s = retry_delay_s
        self._lock = threading.RLock()

    # -- disk ------------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("items") if isinstance(data, dict) else None
        return [i for i in items if isinstance(i, dict)] \
            if isinstance(items, list) else []

    def _save(self, items: list[dict]) -> None:
        terminal = [i for i in items
                    if i.get("status") in ("done", "failed")]
        if len(terminal) > _KEEP_TERMINAL:
            drop = {id(i) for i in terminal[:-_KEEP_TERMINAL]}
            items = [i for i in items if id(i) not in drop]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(
            f"{self.path.name}.tmp{os.getpid()}-"
            f"{threading.get_ident()}")
        tmp.write_text(json.dumps({"items": items}, indent=2,
                                  ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def _mutate(self, fn):
        with self._lock:
            items = self._load()
            out = fn(items)
            self._save(items)
            return out

    # -- write -----------------------------------------------------
    def enqueue(self, task, conversation_id=None, bot_id=None,
                run_id=None, skill=None, actor="ora-dot",
                checkpoint=None, approval_required=False,
                item_id=None, attempts=0, status="queued") -> dict:
        text = str(task or "").strip()
        if not text:
            raise ValueError("resume task is empty")
        if status not in _STATUSES:
            raise ValueError(f"bad resume status: {status}")

        def add(items):
            for i in items:
                if i.get("status") in ("queued", "running") and (
                        (item_id and i.get("id") == item_id)
                        or (run_id and i.get("run_id") == run_id)):
                    return dict(i)      # duplicate enqueue = wahi item
            now = _now_iso()
            cp = dict(checkpoint or {})
            cp.setdefault("completed_steps", [])
            item = {
                "id": item_id or "resume-" + uuid.uuid4().hex[:12],
                "task": _mask(self.settings, text),
                "conversation_id": conversation_id,
                "bot_id": bot_id,
                "run_id": run_id,
                "skill": skill,
                "actor": actor,
                "checkpoint": cp,
                "status": status,
                "attempts": int(attempts),
                "max_attempts": MAX_ATTEMPTS,
                "approval_required": bool(approval_required),
                "blocked_reason": "approval"
                if approval_required else None,
                "last_error": None,
                "next_attempt_at": 0.0,
                "created_at": now,
                "updated_at": now,
            }
            items.append(item)
            return dict(item)

        return self._mutate(add)

    def update_checkpoint(self, item_id, completed_step=None,
                          note=None) -> dict | None:
        def upd(items):
            for i in items:
                if i.get("id") == item_id:
                    cp = i.setdefault("checkpoint", {})
                    steps = cp.setdefault("completed_steps", [])
                    if completed_step:
                        step = _mask(self.settings, completed_step)
                        if step not in steps:
                            steps.append(step)
                    if note is not None:
                        cp["note"] = _mask(self.settings, note)
                    i["updated_at"] = _now_iso()
                    return dict(i)
            return None

        return self._mutate(upd)

    def _set(self, item_id, **fields) -> dict | None:
        def upd(items):
            for i in items:
                if i.get("id") == item_id:
                    i.update(fields)
                    i["updated_at"] = _now_iso()
                    return dict(i)
            return None

        return self._mutate(upd)

    def complete(self, item_id, note=None) -> dict | None:
        if note:
            self.update_checkpoint(item_id, note=note)
        return self._set(item_id, status="done", blocked_reason=None,
                         last_error=None)

    def requeue(self, item_id, error=None) -> dict | None:
        """Offline par ruka kaam wapas queued — online aate hi chalega.
        Attempts khatam ho chuke hon to failed, loop nahi."""
        def upd(items):
            for i in items:
                if i.get("id") == item_id:
                    i["last_error"] = _mask(self.settings, error)[:500]
                    if int(i.get("attempts") or 0) >= int(
                            i.get("max_attempts") or MAX_ATTEMPTS):
                        i["status"] = "failed"
                    else:
                        i["status"] = "queued"
                        i["next_attempt_at"] = (
                            time.time() + self.retry_delay_s)
                    i["updated_at"] = _now_iso()
                    return dict(i)
            return None

        return self._mutate(upd)

    def fail(self, item_id, error=None) -> dict | None:
        return self._set(
            item_id, status="failed",
            last_error=_mask(self.settings, error)[:500])

    def recover_interrupted(self) -> int:
        """Startup: crash/restart ke time jo running tha, wapas queued
        (attempts bache hon to) — wahi kaam khud resume hoga."""
        def upd(items):
            n = 0
            for i in items:
                if i.get("status") == "running":
                    if int(i.get("attempts") or 0) >= int(
                            i.get("max_attempts") or MAX_ATTEMPTS):
                        i["status"] = "failed"
                        i["last_error"] = "attempts exhausted (restart)"
                    else:
                        i["status"] = "queued"
                        i["next_attempt_at"] = 0.0
                    i["updated_at"] = _now_iso()
                    n += 1
            return n

        return self._mutate(upd)

    # -- read / claim ----------------------------------------------
    def get(self, item_id) -> dict | None:
        with self._lock:
            for i in self._load():
                if i.get("id") == item_id:
                    return dict(i)
        return None

    def get_by_run(self, run_id) -> dict | None:
        with self._lock:
            for i in self._load():
                if run_id and i.get("run_id") == run_id:
                    return dict(i)
        return None

    def list(self, status=None) -> list[dict]:
        with self._lock:
            items = self._load()
        if status:
            items = [i for i in items if i.get("status") == status]
        return [dict(i) for i in items]

    def claim_next(self, now=None) -> dict | None:
        """Agla queued kaam atomically running karo (attempts+1).
        Approval-blocked aur due-time se pehle wale skip; attempts
        khatam wale failed mark hokar skip."""
        now = time.time() if now is None else now

        def claim(items):
            for i in items:
                if i.get("status") != "queued":
                    continue
                if _is_stale(i, now):
                    i["status"] = "failed"
                    i["last_error"] = (
                        "stale: queued for over 24h, resume "
                        "expired (attempts "
                        f"{int(i.get('attempts') or 0)})")
                    i["updated_at"] = _now_iso()
                    continue
                if i.get("approval_required") or \
                        i.get("blocked_reason") == "approval":
                    continue
                if float(i.get("next_attempt_at") or 0) > now:
                    continue
                if int(i.get("attempts") or 0) >= int(
                        i.get("max_attempts") or MAX_ATTEMPTS):
                    i["status"] = "failed"
                    i["updated_at"] = _now_iso()
                    continue
                i["status"] = "running"
                i["attempts"] = int(i.get("attempts") or 0) + 1
                i["updated_at"] = _now_iso()
                return dict(i)
            return None

        return self._mutate(claim)


def build_resume_note(item: dict) -> str:
    """Resume turn ka message — original task + checkpoint. Ho chuke
    steps naam se, taaki external action dobara na ho."""
    steps = (item.get("checkpoint") or {}).get("completed_steps") or []
    done = ""
    if steps:
        done = (" These steps are already done; do not repeat them: "
                "" + "; ".join(str(s) for s in steps) + ".")
    return (
        "[Offline resume — not typed by the user] Connection/model "
        "stopped midway and is now back online. Continue the same work from "
        f"where it stopped. Original task: {item['task']}."
        f"{done} If an approval card opens at any step, stop there; "
        "do not bypass the gate. Give the result in this chat.")


class ResumeEngine:
    """Queue ko ek-ek karke chalata hai. Executor async callable hai:
    item -> {ok, approval_required, retryable, error,
    completed_steps}."""

    def __init__(self, queue: ResumeQueue,
                 executor: Callable[[dict], Awaitable[dict]],
                 is_online=None, audit_cb=None):
        self._queue = queue
        # App wiring me queue app.state.settings se dynamic resolve
        # hoti hai (settings swap ho to purani data_dir nahi pakadti).
        self._queue_resolver = None
        self.executor = executor
        self.is_online = is_online
        self.audit_cb = audit_cb
        self._online: bool | None = None
        self._draining = False
        self._running_ids: set[str] = set()

    @property
    def queue(self) -> ResumeQueue:
        if self._queue_resolver is not None:
            return self._queue_resolver()
        return self._queue

    @queue.setter
    def queue(self, value) -> None:
        self._queue = value

    def _audit(self, action, item, status="ok"):
        if self.audit_cb is None:
            return
        with contextlib.suppress(sqlite3.Error, OSError, ValueError):
            self.audit_cb(action, item, status)

    async def drain(self) -> dict:
        """Saare due queued kaam, ek-ek karke. Pehle se drain chal
        raha ho to dusra call turant skip — duplicate online event
        par resume ek hi baar."""
        if self._draining:
            return {"resumed": 0, "done": 0, "failed": 0,
                    "skipped": True}
        self._draining = True
        out = {"resumed": 0, "done": 0, "failed": 0, "skipped": False}
        try:
            while True:
                item = self.queue.claim_next()
                if item is None or item["id"] in self._running_ids:
                    break
                self._running_ids.add(item["id"])
                out["resumed"] += 1
                self._audit("resume-start", item)
                try:
                    result = await self.executor(item)
                except asyncio.CancelledError:
                    self.queue.requeue(item["id"], "resume was stopped")
                    raise
                except (RuntimeError, OSError, ValueError, TypeError,
                        KeyError, AttributeError, sqlite3.Error,
                        TimeoutError) as exc:
                    result = {"ok": False, "retryable": True,
                              "error": f"{type(exc).__name__}: {exc}"}
                finally:
                    self._running_ids.discard(item["id"])
                for step in result.get("completed_steps") or []:
                    self.queue.update_checkpoint(
                        item["id"], completed_step=str(step))
                if result.get("approval_required"):
                    # Card khula: kaam approval + AR-1 ke paas gaya.
                    self.queue.complete(
                        item["id"],
                        note="approval card opened — approval resume will "
                             "carry it forward")
                    out["done"] += 1
                    self._audit("resume-approval", item)
                elif result.get("ok"):
                    self.queue.complete(item["id"])
                    out["done"] += 1
                    self._audit("resume-done", item)
                elif result.get("retryable"):
                    got = self.queue.requeue(
                        item["id"], result.get("error"))
                    if got and got["status"] == "failed":
                        out["failed"] += 1
                    self._audit("resume-requeue", item, "failed")
                else:
                    self.queue.fail(item["id"], result.get("error"))
                    out["failed"] += 1
                    self._audit("resume-failed", item, "failed")
                _fix_bot_status(item, result)
        finally:
            self._draining = False
        return out

    async def observe_online(self, online: bool) -> dict:
        """Health observation: offline -> online transition par (aur
        online rehte hue due kaam aa jaye to) khud resume."""
        if not online:
            self._online = False
            return {"resumed": 0, "done": 0, "failed": 0,
                    "skipped": False, "transition": False}
        transition = self._online is not True
        self._online = True
        out = await self.drain()
        out["transition"] = transition
        return out

    async def startup(self) -> dict:
        """App start: crash wala kaam recover, online ho to resume."""
        self.queue.recover_interrupted()
        online = True
        if self.is_online is not None:
            online = self.is_online()
            if inspect.isawaitable(online):
                online = await online
        return await self.observe_online(bool(online))


def _fix_bot_status(item: dict, result: dict) -> None:
    """Fix-bot status contract (parallel lane): module ho aur
    record_status de to status batao; na ho to fail-open, chup."""
    try:
        from . import fix_bot
    except ImportError:
        return
    record = getattr(fix_bot, "record_status", None)
    if callable(record):
        with contextlib.suppress(RuntimeError, OSError, ValueError,
                                 TypeError, AttributeError):
            record({"source": "offline_resume", "id": item.get("id"),
                    "ok": bool(result.get("ok")),
                    "approval_required": bool(
                        result.get("approval_required"))})


# -- app wiring ------------------------------------------------------

def queue_for(settings) -> ResumeQueue:
    return ResumeQueue(
        Path(settings.data_dir) / "offline_resume_queue.json",
        settings=settings)


def queue_for_app(app) -> ResumeQueue:
    """App ki current settings wali queue (path-wise cached).
    create_app ke baad settings swap ho jaye (tests) to bhi queue
    sahi data_dir me rehti hai, purani jagah nahi likhti."""
    settings = app.state.settings
    path = Path(settings.data_dir) / "offline_resume_queue.json"
    cache = getattr(app.state, "_offline_queues", None)
    if cache is None:
        cache = app.state._offline_queues = {}
    if str(path) not in cache:
        cache[str(path)] = ResumeQueue(path, settings=settings)
    return cache[str(path)]


def note_run_started(app, run) -> None:
    """Chat run shuru hote hi queue me likho (status running,
    attempts=1): restart/crash ho to yahi record resume karayega.
    Temporary aur member-scope runs kabhi nahi. Fail-open: queue ki
    dikkat chat ko nahi rokegi."""
    if not getattr(run, "persist", True):
        return
    if getattr(run, "mu_member_ctx", None):
        return
    if getattr(run, "offline_resume_id", None):
        return
    with contextlib.suppress(OSError, ValueError, AttributeError):
        queue_for_app(app).enqueue(task=run.message,
                      conversation_id=run.conversation_id,
                      bot_id=run.bot_id, run_id=run.id,
                      skill=run.skill, actor=run.actor,
                      attempts=1, status="running")


def _completed_steps(result) -> list[str]:
    steps = []
    if isinstance(result, dict):
        for action in result.get("actions") or []:
            if isinstance(action, dict):
                res = action.get("result") or {}
                if isinstance(res, dict) and res.get("ok"):
                    steps.append(str(action.get("tool") or "tool"))
    return steps


def classify_result(result) -> dict:
    """Agent result -> executor verdict. Ollama down/timeout hi
    retryable hai; approval card khula ho to gate ke paas gaya."""
    if not isinstance(result, dict):
        return {"ok": False, "retryable": False,
                "error": "no result"}
    if result.get("pending_approvals"):
        return {"ok": False, "approval_required": True,
                "completed_steps": _completed_steps(result)}
    if result.get("status") == "failed":
        kind = (result.get("failure") or {}).get("kind")
        return {"ok": False, "retryable": kind in _OFFLINE_KINDS,
                "error": str(result.get("reply") or kind or "failed"),
                "completed_steps": _completed_steps(result)}
    if result.get("status") == "cancelled":
        return {"ok": False, "retryable": False,
                "error": "stopped by the user"}
    return {"ok": True, "completed_steps": _completed_steps(result)}


def note_run_terminal(app, run, result=None, error=None,
                      cancelled=False) -> None:
    """Original run khatam: done/cancelled -> queue done; Ollama
    offline fail -> wapas queued (online aate hi resume); baaki
    fail -> failed. Resume runs engine ke hain, yahan skip."""
    if getattr(run, "offline_resume_id", None):
        return
    with contextlib.suppress(OSError, ValueError, AttributeError):
        queue = queue_for_app(app)
        item = queue.get_by_run(run.id)
        if item is None or item["status"] in ("done", "failed"):
            return
        # Conversation id run ke dauraan banti hai — taaza wala lo.
        if run.conversation_id and not item.get("conversation_id"):
            queue._set(item["id"],
                       conversation_id=run.conversation_id)
        for step in _completed_steps(result):
            queue.update_checkpoint(item["id"], completed_step=step)
        if cancelled:
            queue.complete(item["id"], note="stopped by the user")
            return
        if error is not None:
            adapter = getattr(app.state, "adapter", None)
            online = True
            if adapter is not None:
                with contextlib.suppress(RuntimeError, OSError):
                    online = bool(adapter.is_available())
            if online:
                queue.fail(item["id"], error)
            else:
                queue.requeue(item["id"], error)
            return
        verdict = classify_result(result)
        if verdict.get("approval_required"):
            queue.complete(item["id"],
                           note="approval card khula — approval "
                                "resume carry it forward")
        elif verdict.get("ok"):
            queue.complete(item["id"])
        elif verdict.get("retryable"):
            queue.requeue(item["id"], verdict.get("error"))
        else:
            queue.fail(item["id"], verdict.get("error"))


def make_chat_executor(app):
    """Resume executor: wahi chat run dobara, resume note ke saath,
    usi conversation/bot me — result chat me hi aata hai. Approval
    tools apne normal card gate se hi guzarte hain."""
    async def executor(item: dict) -> dict:
        from .api import _execute_run

        registry = app.state.runs
        run = registry.create(
            message=build_resume_note(item),
            conversation_id=item.get("conversation_id"),
            skill=item.get("skill"), actor="ora-dot", persist=True,
            bot_id=item.get("bot_id"))
        run.offline_resume_id = item["id"]
        # AR-1 wala pattern: naya user message nahi banta, note hi
        # turn hai (resume_actions khaali list = user msg skip).
        run.resume_actions = []
        await _execute_run(app, run)
        if run.status == "cancelled":
            return {"ok": False, "retryable": False,
                    "error": "user ne resume roka"}
        if run.status == "error":
            adapter = getattr(app.state, "adapter", None)
            online = bool(adapter.is_available()) \
                if adapter is not None else True
            return {"ok": False, "retryable": not online,
                    "error": run.error or "run error"}
        return classify_result(run.result)

    return executor


def make_engine(app) -> ResumeEngine:
    from . import audit

    queue = queue_for(app.state.settings)
    app.state.offline_queue = queue

    def audit_cb(action, item, status):
        audit.log_event(
            app.state.db, actor="ora-dot", kind="offline-resume",
            action=action, target=str(item.get("conversation_id")
                                     or item.get("id") or ""),
            detail=f"resume {item.get('id')} attempt "
                   f"{item.get('attempts')}",
            status=status)

    engine = ResumeEngine(
        queue, make_chat_executor(app),
        is_online=lambda: bool(app.state.adapter.is_available()),
        audit_cb=audit_cb)
    engine._queue_resolver = lambda: queue_for_app(app)
    app.state.offline_engine = engine
    return engine


async def poll_loop(engine: ResumeEngine, is_online,
                    poll_seconds: float = POLL_SECONDS) -> None:
    """Ollama health poll (scheduler-loop pattern): offline -> online
    dikhte hi resume. Pehli baar startup recovery bhi yahi karta
    hai. Loop kabhi marta nahi — failed sweep agle poll par phir."""
    engine.queue.recover_interrupted()
    while True:
        try:
            online = await asyncio.to_thread(is_online)
            await engine.observe_online(bool(online))
        except asyncio.CancelledError:
            raise
        except (RuntimeError, OSError, ValueError, sqlite3.Error):
            pass
        await asyncio.sleep(poll_seconds)


_LOOP_TASK = None


def start_poll_loop(app, poll_seconds: float = POLL_SECONDS):
    """Ek process me ek hi poll loop (scheduler P0 guard pattern)."""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return _LOOP_TASK
    engine = getattr(app.state, "offline_engine", None) \
        or make_engine(app)
    _LOOP_TASK = asyncio.create_task(poll_loop(
        engine, lambda: bool(app.state.adapter.is_available()),
        poll_seconds=poll_seconds))
    return _LOOP_TASK


def stop_poll_loop(task) -> None:
    global _LOOP_TASK
    if task is not None:
        task.cancel()
    if _LOOP_TASK is task:
        _LOOP_TASK = None
