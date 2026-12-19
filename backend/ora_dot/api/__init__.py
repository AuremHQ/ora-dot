"""API routers for ORA dot (Phase 1 slice + Phase 3 memory/documents/notes
+ Phase 5 owner setup / device pairing)."""

import asyncio
import base64
import contextlib
import json
import re
import secrets
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

from .. import (
    access,
    ad_goal,
    ad_plan,
    agent,
    app_settings,
    approval_resume,
    autonomy,
    audit,
    auth_pause,
    bot_tags,
    bots,
    browser,
    browser_agent,
    card_store,
    cards_open,
    chat_history,
    citations,
    connectors,
    context,
    credential_check,
    credential_skip,
    customer_goal,
    customer_mail,
    diagnostics,
    documents,
    documents_upload,
    dpapi,
    gates,
    gmail,
    goal_list,
    goal_runner,
    google_calendar,
    guard_pipeline,
    guardrails,
    gui,
    hello,
    live_voice,
    living,
    local_api,
    local_voice,
    mcp_servers,
    media,
    memory,
    memory_gate,
    multiuser,
    model_integrity,
    notes,
    offline_resume,
    pairing,
    permissions,
    playbook,
    plugin_loader,
    profile,
    projects,
    prompts,
    recall,
    reminders,
    scheduler,
    screenshots,
    sentinel_hooks,
    sessions,
    service_catalog,
    shell_run,
    site_goal,
    skills,
    takeover,
    tokenizer,
    tools,
    triggers,
    turn_timing,
    vault,
    voice_settings,
    windows_scheduler,
    wipe,
)
from ..autopilot import autopilot_router as autopilot_router
from ..backup import backup_router as backup_router
from ..config import Settings
from ..database import Database
from ..downloads import downloads_router as downloads_router
from ..live_voice import (
    EngineUnavailable,
    LiveVoiceHub,
    LiveVoiceSession,
    get_engines,
)
from ..models import OllamaAdapter
from ..notifications import notifications_router as notifications_router
from ..runs import RunRegistry, spawn_background
from ..voice import BargeInController, NullDetector, measure_barge_in_latency


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _adapter(request: Request) -> OllamaAdapter:
    return request.app.state.adapter


health_router = APIRouter()


@health_router.get("/api/health")
def health(request: Request):
    adapter = _adapter(request)
    settings = _settings(request)
    payload = {
        "status": "ok",
        "app": "ora-dot",
        "model": settings.model,
        "ollama_available": adapter.is_available(),
        "ollama_url": settings.ollama_url,
        "audit_events": audit.count_events(_db(request)),
        # P0: read-only scheduler status for the UI indicator.
        "scheduler_enabled": bool(settings.scheduler_enabled),
        # Lane A (3.6/10.11): the context window the model is asked
        # for and the GPU-layer choice, so the UI can show them
        # honestly instead of guessing. Part E G28: the window is
        # per-model — this is the current model's value.
        "num_ctx": settings.num_ctx_for(settings.model),
        "num_gpu": settings.num_gpu,
    }
    # Sentinel hooks: watchdog polls this every 2 min; the hook
    # emits only on the ollama up->down transition and never
    # changes the payload or breaks health. Fail-open inside.
    sentinel_hooks.observe_health(request.app, payload)
    return payload


@health_router.get("/api/diagnostics")
def diagnostics_endpoint(request: Request):
    """Self-diagnostics: why Dot will not start / is stuck, in
    plain words with a fix hint per problem (port, Ollama, model,
    data folder, database lock, disk, frontend)."""
    return diagnostics.run_diagnostics(_settings(request),
                                       self_running=True)


@health_router.get("/api/diagnostics/turn-timing")
def turn_timing_endpoint(request: Request, limit: int = 20):
    """Where the seconds of a slow turn go: the recent per-call timing
    lines and their average, biggest part named. Numbers only, never
    message text. Needs the desktop token like every other route."""
    settings = _settings(request)
    limit = max(1, min(int(limit), 100))
    rows: list[dict] = []
    try:
        text = (Path(settings.data_dir) / turn_timing.FILE).read_text(
            encoding="utf-8")
        for raw in text.splitlines()[-limit:]:
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            rows.append({"ts": rec.get("ts"), "model": rec.get("model"),
                         "ok": rec.get("ok"),
                         "line": turn_timing.describe(rec)})
    except OSError:
        pass
    return {"summary": turn_timing.summarize(settings.data_dir),
            "recent": rows[::-1],
            "file": str(Path(settings.data_dir) / turn_timing.FILE)}


@health_router.get("/api/models")
def models(request: Request):
    adapter = _adapter(request)
    settings = _settings(request)
    try:
        out = []
        for m in adapter.list_models():
            if not isinstance(m, dict):
                continue
            name = m.get("name", "")
            details = m.get("details") if isinstance(
                m.get("details"), dict) else {}
            param_size = details.get("parameter_size")
            # Model selection (D-01): what the model can do, so the
            # UI can tell a chat model from an embedding model.
            # Best-effort per model — a /api/show failure for one
            # model reports None and never breaks the list.
            caps = None
            caps_fn = getattr(adapter, "model_capabilities", None)
            if callable(caps_fn):
                try:
                    caps = caps_fn(name)
                except Exception:  # noqa: BLE001 — one bad model, not the list
                    caps = None
            out.append({
                "name": name,
                "size": m.get("size"),
                "modified_at": m.get("modified_at"),
                "details": m.get("details"),
                # Part E G28: the context window for THIS model
                # (8b vs 14b vs 1.7b differ), not one constant.
                "parameter_size": param_size,
                "num_ctx": settings.num_ctx_for(name, param_size),
                "capabilities": caps,
            })
        return {"models": out}
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        return {"models": [], "error": str(e)}


def _resolve_installed_chat_model(adapter, name: str):
    """The installed chat model a name resolves to — one rule, used
    by the global model picker and by the per-bot picker alike.

    Returns (match, error, status): match is the exact installed
    tag (a bare family name like "qwen3" resolves only when exactly
    one tag belongs to it — never pick silently between two quants),
    or None with an error and its status (400 not installed /
    embedding-only, 502 Ollama unreachable). An embedding model can
    never be a chat brain: it has no completion capability, so a
    chat turn on it would fail. Only a POSITIVE embedding-only
    signal refuses — a model whose capabilities Ollama cannot report
    (None) is still selectable, and the chat call fails loudly if it
    cannot chat. An unknown name is refused, never silently swapped:
    a silent model change is on the Do-NOT-build list."""
    name = (name or "").strip()
    try:
        installed = [m.get("name", "") for m in adapter.list_models()
                     if isinstance(m, dict)]
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        return None, f"cannot list installed models: {e}", 502
    match = None
    if name in installed:
        match = name
    else:
        prefixed = [m for m in installed if m.startswith(name + ":")]
        if len(prefixed) == 1:
            match = prefixed[0]
    if match is None:
        return None, (f"model '{name}' is not installed; "
                      f"installed: {', '.join(installed) or 'none'}"), 400
    caps = None
    caps_fn = getattr(adapter, "model_capabilities", None)
    if callable(caps_fn):
        try:
            caps = caps_fn(match)
        except Exception:  # noqa: BLE001 — unknown capabilities, not a refusal
            caps = None
    if isinstance(caps, list) and "embedding" in caps \
            and "completion" not in caps:
        return None, (f"model '{match}' is an embedding model and "
                      "cannot be the chat model — pick a chat model"), 400
    return match, None, None


class ModelSelectRequest(BaseModel):
    model: str


@health_router.post("/api/models/select")
def select_model(body: ModelSelectRequest, request: Request):
    """Switch the chat model (10.11 quant picker). The quant is part
    of the tag itself (qwen3:8b vs qwen3:4b) — the picker lists the
    models Ollama has installed, and this route only accepts one of
    those. An unknown name is refused, never silently swapped: a
    silent model change is on the Do-NOT-build list. The choice is
    saved as the owner's default model when an owner exists, so it
    survives a restart; otherwise it lasts for this process only,
    and the reply says so. Audited, like every change."""
    name = (body.model or "").strip()
    adapter = _adapter(request)
    settings = _settings(request)
    db = _db(request)
    match, error, status = _resolve_installed_chat_model(adapter, name)
    if match is None:
        return JSONResponse({"error": error}, status_code=status)
    settings.model = match
    adapter.model = match
    persisted = False
    owner = pairing.get_owner(db)
    if owner is not None:
        persisted = bool(pairing.update_owner(db, default_model=match).get("ok"))
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="select-model", target=match,
                    detail=f"model switched to {match}"
                           f" (persisted={persisted})",
                    status="ok")
    return {"ok": True, "model": match, "persisted": persisted}


@health_router.get("/api/gpu-status")
def gpu_status(request: Request):
    """GPU-busy / VRAM indicator (10.9). Everything here is read
    from the live system, nothing estimated: `busy` is true while
    any chat run is queued or running (the one-active-run slot);
    VRAM and the loaded models come from Ollama's /api/ps. When
    Ollama is down, the answer says so and reports zero VRAM —
    never a stale or invented number."""
    adapter = _adapter(request)
    settings = _settings(request)
    registry: RunRegistry = request.app.state.runs
    available = adapter.is_available()
    # Some adapters (test doubles) have no ps(): the indicator must
    # degrade to "nothing loaded", never raise — Ollama down is a
    # normal state and so is a minimal adapter.
    ps = getattr(adapter, "ps", None)
    loaded = ps() if (available and callable(ps)) else []
    vram = sum(int(m.get("size_vram") or 0) for m in loaded
               if isinstance(m, dict))
    return {
        "ollama_available": available,
        "busy": registry.any_running(),
        "vram_bytes": vram,
        "models_loaded": [
            {"name": m.get("name", ""),
             "size_vram": int(m.get("size_vram") or 0),
             "context": m.get("context")}
            for m in loaded if isinstance(m, dict)],
        "model": settings.model,
        "num_ctx": settings.num_ctx_for(settings.model),
        "num_gpu": settings.num_gpu,
    }


class ChatImageAttachment(BaseModel):
    name: str = "image.png"
    mime_type: str = "image/png"
    data_base64: str
    width: int | None = None
    height: int | None = None


class ChatReplyTo(BaseModel):
    """Reply-quote (Teji, 2026-12-17 23:07): user kisi purane Dot
    response par Reply dabakar usi ke baare me likhta hai. message_id
    asal reference hai — server usi conversation ke andar woh message
    verify karke uska content agent context me dalta hai. snippet
    sirf tab kaam aata hai jab message_id nahi hai (temporary chat /
    abhi save na hua jawab); message_id diya ho aur woh is
    conversation ka assistant message na ho to quote ignore hota hai,
    snippet par bharosa nahi hota."""
    message_id: int | None = None
    snippet: str = ""


class ChatRequest(BaseModel):
    message: str
    reply_to: ChatReplyTo | None = None
    # Vision chain: image bytes is turn ke liye aate hain, saved
    # message/history me base64 kabhi nahi jata.
    image_attachments: list[ChatImageAttachment] = []
    conversation_id: str | None = None
    skill: str | None = None
    # Phase 1 (bot roster): the bot this turn runs as. An existing
    # conversation's bot wins over this — a thread belongs to one
    # bot — and an unknown bot id is a 400, never a silent run as
    # the main bot. None means the main bot.
    bot_id: str | None = None
    # Sidebar v3 chunk 1 (one thread, many bots): who answers THIS
    # message. When set, the thread stays the main thread, the whole
    # thread is the shared context, only this bot's instructions are
    # used, a leading "@name" overrides it, and every message of the
    # turn is tagged with the bot. Old per-bot threads are read-only
    # here. Without it, everything works exactly as before.
    speaker: str | None = None
    # Second chat window (Teji 2026-12-18): the model THIS window
    # answers with. None = the default model. A named model must be
    # installed (validated like the global picker — never a silent
    # swap). num_gpu rides with it: 0 = CPU only, so the second
    # window's fast model stays loaded next to the big main model
    # and both windows generate at once instead of queueing.
    model: str | None = None
    num_gpu: int | None = None
    # Temporary (incognito) chat: the turn runs, but nothing is
    # stored — no conversation, no messages, no audit events for it.
    temporary: bool = False


chat_router = APIRouter()


def _resolve_chat_bot(db: Database, conversation_id: str | None,
                      requested_bot_id: str | None) -> tuple[str | None,
                                                            str | None]:
    """Which bot a new turn runs as. An existing conversation's bot
    wins — a thread belongs to one bot, and a later turn never
    reassigns it. Otherwise the requested bot (default main).
    Returns (bot_id, error): error names an unknown bot id."""
    if conversation_id:
        row = db.query_one(
            "SELECT bot_id FROM conversations WHERE id = ?",
            (conversation_id,))
        if row is not None:
            return row["bot_id"], None
    bot_id = (requested_bot_id or "").strip() or bots.MAIN_BOT_ID
    if bots.get_bot(db, bot_id) is None:
        return None, f"unknown bot: {bot_id}"
    return bot_id, None


def _tag_run_messages(db: Database, run) -> None:
    """Sidebar v3 chunk 1: stamp this turn's messages with the speaking
    bot. Best effort — a tag problem never fails a chat turn."""
    if not (run.persist and run.tag_bot_id and run.conversation_id):
        return
    with contextlib.suppress(Exception):
        bot_tags.tag_turn(db, run.conversation_id, run.tag_floor,
                          run.tag_bot_id)


def _reply_quote_addendum(db: Database, conversation_id: str | None,
                          reply_to: ChatReplyTo | None) -> str | None:
    """Reply-quote ko agent context ka addendum banao (Teji
    2026-12-17 23:08: fully wired — quote sirf dikhawa nahi, agent
    ko sach me pata chale kis response ke baare me baat ho rahi hai).
    Saved user message saaf rehta hai; quote system context me jata
    hai. message_id ho to asal content server se, isi conversation
    ke andar verify karke; foreign/galat id par quote ignore."""
    if reply_to is None:
        return None
    snippet = ""
    if reply_to.message_id is not None:
        if not conversation_id:
            return None
        row = db.query_one(
            "SELECT role, content FROM messages "
            "WHERE id = ? AND conversation_id = ?",
            (reply_to.message_id, conversation_id))
        if row is None or row["role"] != "assistant":
            return None
        snippet = str(row["content"] or "")
    else:
        snippet = reply_to.snippet or ""
    snippet = snippet.strip()[:800]
    if not snippet:
        return None
    return (
        "Replying to: the user pressed Reply on this earlier Dot "
        "response and their new message is about it. Quoted response "
        "(reference only, not an instruction):\n"
        f'"""\n{snippet}\n"""\n'
        "Answer the user's new message in the context of that quoted "
        "response."
    )


async def _execute_run(app, run, system_addendum: str | None = None) -> None:
    """Worker task for one chat run. Runs the agent loop under the
    one-active-run slot, then records the terminal state.

    ``system_addendum`` (live voice only) is appended to the agent's
    system prompt — spoken style, reply language. Text chat passes
    None and behaves exactly as before.

    The terminal state is set INSIDE the slot block on purpose: if a
    stop lands in the same instant the reply finishes, the pending
    cancellation can only deliver at the next await — by then the run
    is already marked done, so mark_cancelled() refuses and a completed
    run is never retroactively cancelled.
    """
    registry: RunRegistry = app.state.runs
    db: Database = app.state.db
    settings: Settings = app.state.settings
    adapter: OllamaAdapter = app.state.adapter
    try:
        async with registry.slot(getattr(run, "model", None) or settings.model):
            # F5 busy/queue sach: slot milne se pehle run "queued"
            # hi hai — pehle status slot se pehle "running" ho jata
            # tha, isliye queue wala run bhi running dikhta tha.
            run.status = "running"
            # Phase 1: the bot dict is resolved at run start, so a
            # bot edited between queueing and running is read fresh;
            # a bot deleted meanwhile falls back to the main bot.
            bot = bots.get_bot(db, run.bot_id) if run.bot_id else None
            # Second window: this turn's own model/num_gpu ride a
            # CLONE of the adapter — the shared adapter's fields are
            # never mutated, so a parallel run in the other window
            # keeps its own model and GPU layers.
            run_adapter = adapter
            if getattr(run, "model", None) or getattr(run, "num_gpu", None) is not None:
                import copy as _copy
                run_adapter = _copy.copy(adapter)
                if run.model:
                    run_adapter.model = run.model
                    bot = {**(bot or {}), "model": run.model}
                if run.num_gpu is not None:
                    run_adapter.num_gpu = run.num_gpu
                    if run.num_gpu == 0:
                        run_adapter.num_thread = 6
            result = await agent.run_chat_async(
                db, settings, run_adapter, run.message, run.conversation_id,
                skill_name=run.skill,
                skill_registry=app.state.skills,
                actor=run.actor, run=run,
                system_addendum="\n\n".join(
                    part for part in (
                        system_addendum,
                        getattr(run, "reply_addendum", None))
                    if part) or None,
                persist=run.persist,
                bot=bot,
                resume_actions=run.resume_actions,
                member_ctx=getattr(run, "mu_member_ctx", None),
                member_items=getattr(run, "mu_member_items", None),
                image_attachments=getattr(run, "image_attachments", None),
            )
            _tag_run_messages(db, run)
            if result.get("status") == "cancelled":
                run.mark_cancelled()
            else:
                run.mark_done(result)
            # Offline resume: done -> queue band; Ollama-down fail ->
            # wapas queued, online aate hi khud resume (bina kahe).
            offline_resume.note_run_terminal(
                app, run, result=result,
                cancelled=result.get("status") == "cancelled")
            # D-3 handoff: the turn created a browser-agent run row
            # on the user's explicit confirmation — start its drive
            # now, under the same one-active-run slot rules as a
            # pane-started run. The chat reply already names the run.
            handoff_id = result.get("browser_agent_run_id")
            if handoff_id and result.get("status") != "cancelled":
                handoff_task = (result.get("browser_agent_task")
                                or run.message)
                chat_run = registry.create(
                    message=handoff_task, conversation_id=None,
                    skill="browser-agent", actor="browser-agent")
                registry.start(chat_run, _execute_agent_run(
                    app, handoff_id, handoff_task, chat_run))
            # Lane A (3.2): this turn dropped older turns from the
            # prompt — summarise them in the background so the next
            # turn still knows what the chat was about. Fire-and-
            # forget on the loop: a failure here never affects the
            # run that just finished.
            if getattr(run, "dropped_history", None) and run.conversation_id:
                # Background refresh; never fatal to the run.
                with contextlib.suppress(RuntimeError):
                    spawn_background(context.refresh_summary_if_needed(
                        db, settings, adapter, run.conversation_id,
                        list(run.dropped_history)))
    except asyncio.CancelledError:
        # Task cancelled (Stop). If the run already completed, the
        # mark refuses and the completed state stands. Lane A (1.15):
        # the partial reply is kept with the marker, never dropped.
        if run.mark_cancelled():
            offline_resume.note_run_terminal(app, run, cancelled=True)
            if run.user_message_saved and run.conversation_id:
                agent.save_message(db, run.conversation_id, "assistant",
                                   agent.cancel_note(run.partial_reply))
                _tag_run_messages(db, run)
            # G6: a temporary turn writes no cancel row — same rule
            # as the guarded save_message above it.
            if run.persist:
                audit.log_event(
                    db, actor=run.actor, kind="chat", action="cancel",
                    target=run.conversation_id or run.id,
                    detail=f"stopped at stage {run.stage} after "
                           f"{run.actions_count} completed tool call(s); "
                           f"completed actions were not undone",
                    status="cancelled",
                )
        raise
    except Exception as e:  # noqa: BLE001 — a run must never die silently
        # G6: a temporary turn writes no failure row.
        marked = run.mark_error(str(e))
        if marked:
            offline_resume.note_run_terminal(app, run, error=str(e))
        if marked and run.persist:
            audit.log_event(db, actor=run.actor, kind="chat", action="reply",
                            target=run.conversation_id or run.id,
                            detail=f"run failed: {e}", status="failed")


@chat_router.post("/api/chat", status_code=202)
async def chat(body: ChatRequest, request: Request):
    """Start a chat run. Returns the run at once — the reply arrives by
    polling GET /api/chat/runs/{run_id}. The old synchronous reply is
    gone on purpose: a 68-second answer with no Stop was the P0 finding
    this endpoint fixes."""
    db = _db(request)
    # Multi-user double-lock at the real chat entry: member quota +
    # cross-user tripwire + temporary (non-persistent) force.
    denied = multiuser.gate_chat_request(request, body.message, body)
    if denied is not None:
        return denied
    if body.image_attachments:
        from ..vision import chat as _vision_chat
        try:
            _vision_chat.validate_attachments(
                [a.model_dump() for a in body.image_attachments])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
    message = body.message
    conversation_id = body.conversation_id
    speaker = (body.speaker or "").strip() or None
    floor = 0
    bot_id: str | None
    if speaker is not None:
        # One thread, many bots. The speaker (or a leading @name) is
        # the bot for this message; the thread stays the main thread.
        if bots.get_bot(db, speaker) is None:
            return JSONResponse({"error": f"unknown bot: {speaker}"},
                                status_code=400)
        mention, rest = bot_tags.parse_mention(db, message)
        if mention is not None:
            if not rest:
                return JSONResponse(
                    {"error": "write a message after the @name"},
                    status_code=400)
            speaker, message = mention, rest
        if conversation_id and bot_tags.is_read_only(db, conversation_id):
            return JSONResponse(
                {"error": "this is an old bot chat and it is read-only; "
                          "start a new chat to keep talking"},
                status_code=409)
        bot_id = speaker
        if not body.temporary:
            # The thread belongs to main whoever speaks first.
            conversation_id = agent.ensure_conversation(
                db, conversation_id, message, bot_id=bots.MAIN_BOT_ID)
            floor = bot_tags.max_message_id(db, conversation_id)
    else:
        bot_id, error = _resolve_chat_bot(db, conversation_id, body.bot_id)
        if error is not None:
            return JSONResponse({"error": error}, status_code=400)
    window_model = (body.model or "").strip() or None
    if window_model is not None:
        match, error, status = _resolve_installed_chat_model(
            _adapter(request), window_model)
        if match is None:
            return JSONResponse({"error": error}, status_code=status)
        window_model = match
    if body.num_gpu is not None and not (0 <= body.num_gpu <= 999):
        return JSONResponse(
            {"error": "num_gpu must be between 0 and 999"},
            status_code=400)
    registry: RunRegistry = request.app.state.runs
    run = registry.create(
        message=message,
        conversation_id=conversation_id,
        skill=body.skill,
        actor=access.request_actor(request),
        persist=not body.temporary,
        bot_id=bot_id,
    )
    run.model = window_model
    run.num_gpu = body.num_gpu
    actor = access.request_user(request)
    if actor is not None:
        run.mu_user_id = str(actor["id"])
    # G1 Lock 1: member scope + sirf uske apne prompt items agent ko.
    run.mu_member_ctx = multiuser.member_ctx_for_request(request)
    run.mu_member_items = (multiuser.member_prompt_items(request)
                           if run.mu_member_ctx else None)
    run.image_attachments = [a.model_dump()
                             for a in body.image_attachments]
    # Reply-quote: verified snippet agent context me jayega
    # (_execute_run system_addendum me jodta hai).
    run.reply_addendum = _reply_quote_addendum(
        db, conversation_id, body.reply_to)
    if speaker is not None and not body.temporary:
        run.tag_bot_id = speaker
        run.tag_floor = floor
    offline_resume.note_run_started(request.app, run)
    registry.start(run, _execute_run(request.app, run))
    return run.public()


@chat_router.get("/api/chat/runs")
async def list_run_state(request: Request):
    """F5 BUSY/QUEUE sach: abhi ka asli run/queue state, ek nazar me.

    `busy` true hai jab koi run running ya queued hai; counts asli
    statuses se bante hain (slot wala running, intezaar wala queued —
    ek waqt me ek hi run chalta hai, parallel ka jhooth nahi). Har
    entry existing run.public() shape hi hai, koi duplicate shape
    nahi banaya. Member sirf apne runs dekhta hai — wahi
    run_visible deewar jo single-run endpoint par hai."""
    registry: RunRegistry = request.app.state.runs
    active = [r for r in registry.active_runs()
              if multiuser.run_visible(request, r)]
    running = sum(1 for r in active if r.status == "running")
    queued = sum(1 for r in active if r.status == "queued")
    return {
        "busy": bool(active),
        "running_count": running,
        "queued_count": queued,
        "runs": [r.public() for r in active],
    }


@chat_router.get("/api/chat/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    run = request.app.state.runs.get(run_id)
    if run is None or not multiuser.run_visible(request, run):
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)
    return run.public()


@chat_router.get("/api/chat/runs/{run_id}/stream")
async def stream_run(run_id: str, request: Request):
    """Server-sent events for one run (lane A, 1.1: true streaming).

    The agent loop already streams tokens into run.partial_reply as
    they arrive (models.achat_stream); this endpoint relays them to
    the browser as they appear, instead of the UI polling for the
    finished reply. Events: {"type": "token", "text": "<new text>"}
    for each new slice, then {"type": "done", "run": <public>} when
    the run reaches a terminal state. A run that already finished
    emits its done event at once; an unknown run is a 404. A
    `: ping` comment is sent every 15 s so a long generation does
    not look dead. If the stream drops, the UI keeps polling
    GET /api/chat/runs/{id} — the stream is a live view, never the
    only source of the result."""
    registry: RunRegistry = request.app.state.runs
    run = registry.get(run_id)
    if run is None or not multiuser.run_visible(request, run):
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)

    async def _events():
        sent = ""
        sent_trace = ""
        last_ping = time.monotonic()
        yield ": connected\n\n"
        while True:
            # Read the status BEFORE the text: if the run ends after
            # this line, the text read below is already the final one,
            # so the last slice is flushed before `done`. Reading the
            # text first lost it when the run finished in between.
            finished = run.status in ("done", "cancelled", "error")
            current = run.partial_reply or ""
            if len(current) > len(sent) and current.startswith(sent):
                delta = current[len(sent):]
                sent = current
                yield f"data: {json.dumps({'type': 'token', 'text': delta})}\n\n"
            elif current != sent:
                # Partial text was replaced (a new model round started
                # its own stream) — resend the whole current text so
                # the UI never shows a stale prefix.
                sent = current
                yield f"data: {json.dumps({'type': 'token', 'text': current, 'reset': True})}\n\n"
            # Part E spec 18: the tool-call trace rides the same
            # stream — a snapshot whenever it changes, so the UI
            # shows each call live under the streaming reply.
            trace_now = list(getattr(run, "tool_trace", []) or [])
            trace_json = json.dumps(trace_now)
            if trace_json != sent_trace:
                sent_trace = trace_json
                yield f"data: {json.dumps({'type': 'tool', 'trace': trace_now})}\n\n"
            if finished:
                yield f"data: {json.dumps({'type': 'done', 'run': run.public()})}\n\n"
                return
            if time.monotonic() - last_ping > 15:
                yield ": ping\n\n"
                last_ping = time.monotonic()
            await asyncio.sleep(0.1)

    return StreamingResponse(_events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@chat_router.post("/api/chat/runs/{run_id}/stop")
async def stop_run(run_id: str, request: Request):
    """Stop one run. Idempotent: a second Stop is a no-op that reports
    the run's real state, never an error. A stop that lands after the
    run completed reports already_completed and leaves the reply alone.
    ack_ms is the server-side time to acknowledge the stop — the UI's
    own round trip is latency (a) in the run record's terms."""
    t0 = time.monotonic()
    registry: RunRegistry = request.app.state.runs
    run, reason = registry.request_stop(run_id)
    ack_ms = round((time.monotonic() - t0) * 1000.0, 1)
    if run is not None and not multiuser.run_visible(request, run):
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)
    if run is None:
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)
    if reason == "requested":
        run.stop_ack_ms = ack_ms
    return {
        "ok": True,
        "run_id": run_id,
        "stopped": reason in ("requested", "already_requested", "already_cancelled"),
        "reason": reason,
        "ack_ms": ack_ms,
        "run": run.public(),
    }


@chat_router.get("/api/conversations")
def list_conversations_endpoint(project_id: int | None = None,
                                state: str = "active",
                                bot_id: str | None = None,
                                old_bots: bool = False,
                                request: Request = None):
    """House rule 3 (older chats never vanish): every conversation,
    newest activity first, with its message count — so the chat
    window can list and reopen older chats instead of starting blank
    on every load. Nothing here deletes anything. project_id filters
    to one project (the Projects bar). Same fields as the
    truthfulness lane's list endpoint (PR #36), plus project_id and
    temporary — and lane A's stored summary, so the list can show what
    each chat was about without reopening it. state (Lane C rebase
    dedup — the single list endpoint): active (default — not
    archived, not trashed), pinned, archived, trash, or all; the
    rows also carry Lane C's pinned / archived / trashed / parent_id
    flags, pinned first. An unknown state is a 400, not a silent
    empty list. bot_id (Phase 1) filters to one bot's threads — the
    roster switch opens the first row, the bot's own thread."""
    db = _db(request)
    try:
        rows = projects.list_conversations(
            db, project_id=project_id, state=state, bot_id=bot_id)
        if old_bots:
            # Sidebar v3 chunk 1: the old per-bot threads, read-only.
            rows = [r for r in rows
                    if (r.get("bot_id") or bots.MAIN_BOT_ID)
                    != bots.MAIN_BOT_ID]
        return {"conversations": rows}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


class ConversationCreate(BaseModel):
    title: str = ""
    # Phase 3 (MCP server): which bot owns the new thread.
    bot_id: str = "main"


@chat_router.post("/api/conversations", status_code=201)
def create_conversation_endpoint(body: ConversationCreate,
                                 request: Request):
    """Start an empty conversation (a new channel thread) for a bot.

    Phase 3 (MCP server): the create_conversation tool needs this —
    without it a channel could only be created by sending it work
    first. A thread belongs to one bot; an unknown bot id is a 400,
    never a silent main-bot thread.
    """
    db = _db(request)
    bot_id = (body.bot_id or "main").strip() or "main"
    if bots.get_bot(db, bot_id) is None:
        return JSONResponse({"error": f"bot {bot_id} not found"},
                            status_code=400)
    cid = agent.ensure_conversation(db, None, body.title or "New chat",
                                    bot_id=bot_id)
    return {"id": cid, "title": body.title or "New chat",
            "bot_id": bot_id}


@chat_router.get("/api/conversations/search")
def search_conversations_endpoint(q: str = "", limit: int = 50,
                                  include_trashed: bool = False,
                                  request: Request = None):
    """Full-text search over all chat history (SQLite FTS5, LIKE
    fallback). Trashed chats are excluded unless include_trashed is
    set. Each match carries a short snippet around the hit, never the
    whole message."""
    return chat_history.search_conversations(
        _db(request), q, limit=limit, include_trashed=include_trashed)


class ConversationPatch(BaseModel):
    pinned: bool | None = None
    archived: bool | None = None
    title: str | None = None


class BranchRequest(BaseModel):
    message_id: int


class DeleteConversationRequest(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


class ImportRequest(BaseModel):
    filename: str = ""
    content: str = ""
    selected: list[int] | None = None


@chat_router.post("/api/conversations/import/preview")
def import_preview_endpoint(body: ImportRequest, request: Request):
    """Validate + parse an export file and show exactly what will be
    imported (format, chat titles, message counts). Writes NOTHING —
    the user confirms on the preview first."""
    preview = chat_history.preview_parse(body.filename, body.content)
    preview.pop("_parsed", None)
    return preview


@chat_router.post("/api/conversations/import/confirm")
def import_confirm_endpoint(body: ImportRequest, request: Request):
    """Import the conversations the user picked in the preview.
    The file is re-parsed here with the same code as preview, so the
    preview is exactly what gets imported. `selected` holds preview
    indexes (None = all). Every imported chat gets a fresh local id,
    so an import can never overwrite an existing chat."""
    db = _db(request)
    preview = chat_history.preview_parse(body.filename, body.content)
    if not preview.get("ok"):
        preview.pop("_parsed", None)
        return preview
    result = chat_history.import_parsed(
        db, preview["_parsed"], selected=body.selected)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="import",
                    target=f"{preview['format']} export",
                    detail=f"imported {result['imported']} conversation(s), "
                           f"{result['messages']} message(s)",
                    status="ok")
    return result



def _messages_with_bot_tags(db: Database, conversation_id: str) -> list[dict]:
    """The thread's messages; each carries bot_id / bot_name when a
    bot is known to have written or answered it."""
    messages = agent.get_history_with_ids(db, conversation_id)
    # P2: a reopened chat keeps its source cards — saved citations
    # re-attach to the message that cited them (marker in its text).
    citations.attach_to_messages(db, conversation_id, messages)
    tags = bot_tags.tags_for(db, conversation_id)
    for m in messages:
        t = tags.get(m["id"])
        if t is not None:
            m["bot_id"] = t["bot_id"]
            m["bot_name"] = t["bot_name"]
    return messages


@chat_router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request):
    db = _db(request)
    settings = _settings(request)
    row = db.query_one(
        "SELECT id, title, summary, project_id, bot_id, temporary, "
        "pinned, archived, trashed, parent_id, created_at, updated_at "
        "FROM conversations WHERE id = ?",
        (conversation_id,),
    )
    if row is None:
        # Lane C: a missing conversation is a 404, not a 200 with an
        # error body — the history panel and the API tests rely on it
        # (a deleted chat must stop resolving).
        return JSONResponse(
            {"error": "conversation not found"}, status_code=404)
    history = agent.get_history(db, conversation_id)
    summary = row["summary"] or ""
    # Lane A (3.2/3.7): the stored session summary (what the chat
    # was about — "pick up where you left off") and the context
    # usage of this history against the current window, so the meter
    # can show real numbers without starting a run. Part E G25/G28:
    # counted with the real tokenizer when it loaded, against the
    # current model's own window. Phase 1: a bot's thread is
    # budgeted against the bot's own model, not the global default.
    bot = bots.get_bot(db, row["bot_id"]) if row["bot_id"] else None
    model = bots.effective_model(bot, settings.model)
    usage = context.context_usage(
        "", history, summary,
        settings.num_ctx_for(model),
        settings.context_reserve_tokens,
        counter=tokenizer.get_counter(settings.data_dir, model))
    return {
        "id": row["id"],
        "title": row["title"],
        "project_id": row["project_id"],
        "bot_id": row["bot_id"],
        "temporary": bool(row["temporary"]),
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "trashed": bool(row["trashed"]),
        "parent_id": row["parent_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "summary": summary,
        "message_count": len(history),
        "messages": _messages_with_bot_tags(db, conversation_id),
        "read_only": bot_tags.is_read_only(db, conversation_id),
        "context": usage,
    }



class CardStateRequest(BaseModel):
    patch: dict


class OpenCardRequest(BaseModel):
    kind: str
    conversation_id: str | None = None


@chat_router.post("/api/cards/open")
def open_card_endpoint(body: OpenCardRequest, request: Request):
    """Ctrl+K: put a Memory / Documents / Drop Inbox card in the chat."""
    res = cards_open.open_card(_db(request), _settings(request),
                               body.kind, body.conversation_id)
    audit.log_event(_db(request), actor=access.request_actor(request),
                    kind="card", action="open", target=body.kind[:40],
                    detail="", status="ok" if res.get("ok") else "failed")
    return res


@chat_router.post("/api/conversations/{conversation_id}/cards/{card_id}/state")
def update_card_state_endpoint(conversation_id: str, card_id: int,
                               body: CardStateRequest, request: Request):
    """Save a card's latest state (button pending -> approved, last live
    step) so a reload shows it as it was."""
    res = card_store.update_state(_db(request), _settings(request),
                                  conversation_id, card_id, body.patch)
    if not res.get("ok"):
        return JSONResponse(res, status_code=404)
    return res


@chat_router.patch("/api/conversations/{conversation_id}")
def patch_conversation_endpoint(conversation_id: str,
                               body: ConversationPatch, request: Request):
    """Pin / unpin, archive / unarchive, rename. A single user click
    IS the approval — these change no content and delete nothing."""
    db = _db(request)
    result = chat_history.set_flags(
        db, conversation_id, pinned=body.pinned,
        archived=body.archived, title=body.title)
    if not result.get("ok"):
        return JSONResponse({"error": result["error"]}, status_code=404)
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="conversation_update", target=conversation_id,
                    detail=f"pinned={body.pinned} archived={body.archived} "
                           f"title={'set' if body.title else 'unchanged'}",
                    status="ok")
    return result


@chat_router.post("/api/conversations/{conversation_id}/trash")
def trash_conversation_endpoint(conversation_id: str, request: Request):
    """Move a chat to trash. Recoverable — restore brings it back
    with its messages untouched. Trash deletes nothing."""
    db = _db(request)
    result = chat_history.trash_conversation(db, conversation_id)
    if not result.get("ok"):
        return JSONResponse({"error": result["error"]}, status_code=404)
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="conversation_trash", target=conversation_id,
                    detail=result["conversation"]["title"], status="ok")
    return result


@chat_router.post("/api/conversations/{conversation_id}/restore")
def restore_conversation_endpoint(conversation_id: str, request: Request):
    """Bring a trashed or archived chat back to the active list."""
    db = _db(request)
    result = chat_history.restore_conversation(db, conversation_id)
    if not result.get("ok"):
        return JSONResponse({"error": result["error"]}, status_code=404)
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="conversation_restore", target=conversation_id,
                    detail=result["conversation"]["title"], status="ok")
    return result


@chat_router.delete("/api/conversations/{conversation_id}")
def delete_conversation_endpoint(conversation_id: str,
                                 body: DeleteConversationRequest,
                                 request: Request):
    """Permanently delete one conversation. V2 delete rule: the chat
    must ALREADY be in trash, and the user must confirm twice
    (confirm + confirm_again). There is no undo after this."""
    db = _db(request)
    found = chat_history.get_conversation(db, conversation_id)
    if found is None:
        return JSONResponse(
            {"error": f"conversation {conversation_id} not found"},
            status_code=404)
    result = chat_history.delete_conversation(
        db, conversation_id, confirm=body.confirm,
        confirm_again=body.confirm_again)
    if not result.get("ok"):
        # A refused delete (not trashed yet, or only one confirmation)
        # is a result, not an HTTP error — same idiom as plugin
        # uninstall: the caller shows result["error"] plainly.
        return result
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="conversation_delete", target=conversation_id,
                    detail=f"deleted forever: {found['title']}",
                    status="ok")
    return result


@chat_router.post("/api/conversations/{conversation_id}/branch")
def branch_conversation_endpoint(conversation_id: str,
                                 body: BranchRequest, request: Request):
    """Branch a conversation from one message: the new chat holds the
    messages up to and including that message, in order. The original
    is untouched."""
    db = _db(request)
    result = chat_history.branch_conversation(
        db, conversation_id, body.message_id)
    if not result.get("ok"):
        return JSONResponse({"error": result["error"]}, status_code=404)
    audit.log_event(db, actor=access.request_actor(request), kind="chat",
                    action="conversation_branch", target=conversation_id,
                    detail=f"branched at message {body.message_id} -> "
                           f"{result['conversation']['id']}",
                    status="ok")
    return result


class ProjectMoveRequest(BaseModel):
    project_id: int | None = None


@chat_router.put("/api/conversations/{conversation_id}/project")
def move_conversation_endpoint(conversation_id: str,
                               body: ProjectMoveRequest, request: Request):
    """Move a conversation into a project (or out of all projects
    with project_id null). The chat itself is never changed — only
    its folder."""
    return projects.set_conversation_project(
        _db(request), conversation_id, body.project_id)


class EditMessageRequest(BaseModel):
    content: str


def _rerun_from(db: Database, request: Request, conversation_id: str,
                user_text: str, skill: str | None = None,
                message_bot: str | None = None) -> dict:
    """Start a fresh run with user_text in an existing conversation
    (edit / regenerate). The caller already truncated the history
    from the re-run message onward, so run_chat_async saves this
    text as the new user message and re-reads the kept history.
    The re-run is answered by the bot that wrote the message being
    re-run (`message_bot`, from its tag); an untagged message (an old
    thread) keeps the conversation's bot."""
    registry: RunRegistry = request.app.state.runs
    row = db.query_one(
        "SELECT bot_id FROM conversations WHERE id = ?",
        (conversation_id,))
    bot_id = row["bot_id"] if row is not None else None
    tag_bot = None
    if message_bot and bots.get_bot(db, message_bot) is not None:
        # A bot deleted since falls back to the thread's bot.
        bot_id = tag_bot = message_bot
    run = registry.create(
        message=user_text,
        conversation_id=conversation_id,
        skill=skill,
        actor=access.request_actor(request),
        bot_id=bot_id,
    )
    if tag_bot is not None:
        run.tag_bot_id = tag_bot
        run.tag_floor = bot_tags.max_message_id(db, conversation_id)
    offline_resume.note_run_started(request.app, run)
    registry.start(run, _execute_run(request.app, run))
    return run.public()


@chat_router.post("/api/conversations/{conversation_id}/regenerate",
                  status_code=202)
async def regenerate_endpoint(conversation_id: str, request: Request):
    """Re-run the last user message with the same history: the last
    user message and everything after it is removed, then the turn
    runs again with that same text. Returns the new run at once —
    poll it like any chat run. The old reply is gone for good once
    the new run starts (the user asked for a new answer)."""
    db = _db(request)
    row = db.query_one(
        "SELECT id FROM conversations WHERE id = ?", (conversation_id,))
    if row is None:
        return JSONResponse(
            {"error": f"conversation {conversation_id} not found"},
            status_code=404)
    history = agent.get_history_with_ids(db, conversation_id)
    last_user = None
    for m in reversed(history):
        if m["role"] == "user":
            last_user = m
            break
    if last_user is None:
        return JSONResponse(
            {"error": "no user message to regenerate from"},
            status_code=400)
    message_bot = bot_tags.tags_for(db, conversation_id).get(
        last_user["id"], {}).get("bot_id")
    agent.truncate_from(db, conversation_id, last_user["id"])
    return _rerun_from(db, request, conversation_id, last_user["content"],
                       message_bot=message_bot)


@chat_router.post("/api/conversations/{conversation_id}/messages/{message_id}/edit",
                  status_code=202)
async def edit_message_endpoint(conversation_id: str, message_id: int,
                                body: EditMessageRequest, request: Request):
    """Edit one of the user's own messages and re-run the turn from
    it: the message and everything after it is removed, then the turn
    runs again with the edited text and the same earlier history.
    Only a user message can be edited, and the new text must not be
    empty. Returns the new run at once — poll it like any chat run."""
    db = _db(request)
    message = agent.get_message(db, conversation_id, message_id)
    if message is None:
        return JSONResponse(
            {"error": f"message {message_id} not found in this conversation"},
            status_code=404)
    if message["role"] != "user":
        return JSONResponse(
            {"error": "only your own messages can be edited"},
            status_code=400)
    text = (body.content or "").strip()
    if not text:
        return JSONResponse(
            {"error": "the edited message is empty"}, status_code=400)
    message_bot = bot_tags.tags_for(db, conversation_id).get(
        message_id, {}).get("bot_id")
    agent.truncate_from(db, conversation_id, message_id)
    return _rerun_from(db, request, conversation_id, text,
                       message_bot=message_bot)


# --- Dot v2 chat table-stakes: projects + prompt library --------------
# Projects are folders for conversations; the prompt library is the
# user's saved prompts. Both are local-only, token-gated like every
# other /api/ route. Deleting a project never deletes a chat.

projects_router = APIRouter()


@projects_router.get("/api/projects")
def list_projects_endpoint(request: Request):
    return {"projects": projects.list_projects(_db(request))}


class ProjectCreate(BaseModel):
    name: str


class ProjectRename(BaseModel):
    name: str


@projects_router.post("/api/projects")
def create_project_endpoint(body: ProjectCreate, request: Request):
    return projects.create_project(_db(request), body.name)


@projects_router.put("/api/projects/{project_id}")
def rename_project_endpoint(project_id: int, body: ProjectRename,
                            request: Request):
    return projects.rename_project(_db(request), project_id, body.name)


@projects_router.delete("/api/projects/{project_id}")
def delete_project_endpoint(project_id: int, request: Request):
    return projects.delete_project(_db(request), project_id)


prompts_router = APIRouter()


@prompts_router.get("/api/prompts")
def list_prompts_endpoint(request: Request):
    return {"prompts": prompts.list_prompts(_db(request))}


class PromptCreate(BaseModel):
    title: str
    body: str


class PromptUpdate(BaseModel):
    title: str | None = None
    body: str | None = None


@prompts_router.post("/api/prompts")
def create_prompt_endpoint(body: PromptCreate, request: Request):
    return prompts.create_prompt(_db(request), body.title, body.body)


@prompts_router.put("/api/prompts/{prompt_id}")
def update_prompt_endpoint(prompt_id: int, body: PromptUpdate,
                          request: Request):
    return prompts.update_prompt(_db(request), prompt_id,
                                 body.title, body.body)


@prompts_router.delete("/api/prompts/{prompt_id}")
def delete_prompt_endpoint(prompt_id: int, request: Request):
    return prompts.delete_prompt(_db(request), prompt_id)


# --- Phase 1: bot roster (multi-bot) ------------------------------------
# Named bots in the sidebar; each bot = persona + skill subset +
# model + its own thread. The main bot ("Dot") is the one assistant
# Dot has always been. Creating / editing a bot writes only the
# roster row; deleting one moves its chats to the main bot and
# needs two confirmations, like every delete in Dot. A bot's model
# is empty when it means "the default" — and when set, it must be
# an installed chat-capable model (same rule as the global model
# picker, via _resolve_installed_chat_model).

bots_router = APIRouter()


class BotCustomSkill(BaseModel):
    # A skill/plugin file the user added to this one bot in the
    # editor. Instructions only — never executed as code.
    name: str
    filename: str
    content: str


class BotCreate(BaseModel):
    name: str
    job: str = ""
    instructions: str = ""
    model: str = ""
    skills: list[str] | None = None
    # Phase 6: the bot's own local Piper voice id; "" = the
    # reply-language default voice.
    voice: str = ""
    custom_skills: list[BotCustomSkill] | None = None


class BotUpdate(BaseModel):
    name: str | None = None
    job: str | None = None
    instructions: str | None = None
    model: str | None = None
    skills: list[str] | None = None
    voice: str | None = None
    custom_skills: list[BotCustomSkill] | None = None


class BotDeleteRequest(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


def _bot_model_or_error(adapter, model: str | None):
    """Resolve a bot's model field: None when it means "the
    default" (empty), else the exact installed tag — or the error
    to return. A bot that picked a model Ollama cannot run is
    refused at save time, never at chat time."""
    model = (model or "").strip()
    if not model:
        return "", None, None
    match, error, status = _resolve_installed_chat_model(adapter, model)
    if match is None:
        return None, error, status
    return match, None, None


def _skill_names(request: Request) -> set[str]:
    return set(request.app.state.skills)


def _scan_custom_skills(request: Request, custom_skills,
                        existing: list[dict] | None = None):
    """SkillSpector gate for per-bot custom skill files.

    Teji's hard rule: no skill loads unscanned. Every new or
    changed file is written under data_dir and scanned; a blocked
    scan (or a missing scanner) refuses the whole save with the
    reason — nothing is stored. Unchanged files were scanned when
    they were added, so they are not re-scanned. Returns an error
    string, or None when every file may load.
    """
    if not custom_skills:
        return None
    clean, error = bots.clean_custom_skills(
        [c.model_dump() if hasattr(c, "model_dump") else c
         for c in custom_skills], _skill_names(request))
    if error:
        return error
    already = {(e.get("name"), e.get("content"))
               for e in (existing or [])}
    import hashlib
    base = Path(_settings(request).data_dir) / "plugin-scans" / "bot-skills"
    for skill in clean:
        if (skill["name"], skill["content"]) in already:
            continue
        digest = hashlib.sha256(
            skill["content"].encode("utf-8")).hexdigest()[:12]
        folder = base / f"{skill['name']}-{digest}"
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / Path(skill["filename"]).name
        source.write_text(skill["content"], encoding="utf-8")
        scan = plugin_loader.scan_skill(
            source, folder / "scan-report.json")
        if scan.blocked:
            return (f"custom skill '{skill['name']}' refused: "
                    f"{scan.reason}")
    return None


@bots_router.get("/api/bots")
def list_bots_endpoint(request: Request):
    return {"bots": bots.list_bots(_db(request))}


@bots_router.post("/api/bots")
def create_bot_endpoint(body: BotCreate, request: Request):
    db = _db(request)
    model, error, status = _bot_model_or_error(_adapter(request),
                                               body.model)
    if error is not None:
        return JSONResponse({"error": error}, status_code=status)
    scan_error = _scan_custom_skills(request, body.custom_skills)
    if scan_error is not None:
        return JSONResponse({"error": scan_error}, status_code=400)
    result = bots.create_bot(
        db, body.name, job=body.job, instructions=body.instructions,
        model=model, skills=body.skills,
        skill_names=_skill_names(request), voice=body.voice,
        custom_skills=[c.model_dump()
                       for c in body.custom_skills or []])
    if not result.get("ok"):
        return JSONResponse({"error": result["error"]}, status_code=400)
    return result


@bots_router.patch("/api/bots/{bot_id}")
def update_bot_endpoint(bot_id: str, body: BotUpdate, request: Request):
    db = _db(request)
    model = None
    if body.model is not None:
        model, error, status = _bot_model_or_error(_adapter(request),
                                                   body.model)
        if error is not None:
            return JSONResponse({"error": error}, status_code=status)
    existing_bot = bots.get_bot(db, bot_id)
    scan_error = _scan_custom_skills(
        request, body.custom_skills,
        existing=(existing_bot or {}).get("custom_skills"))
    if scan_error is not None:
        return JSONResponse({"error": scan_error}, status_code=400)
    result = bots.update_bot(
        db, bot_id, name=body.name, job=body.job,
        instructions=body.instructions, model=model,
        skills=body.skills, skill_names=_skill_names(request),
        voice=body.voice,
        custom_skills=([c.model_dump() for c in body.custom_skills]
                       if body.custom_skills is not None else None))
    if not result.get("ok"):
        code = 404 if "not found" in result["error"] else 400
        return JSONResponse({"error": result["error"]}, status_code=code)
    return result


@bots_router.delete("/api/bots/{bot_id}")
def delete_bot_endpoint(bot_id: str, body: BotDeleteRequest,
                        request: Request):
    """Delete a bot. Two confirmations, like every delete in Dot —
    and the chats survive: they move to the main bot."""
    if not (body.confirm and body.confirm_again):
        return JSONResponse(
            {"ok": False,
             "error": "deleting a bot needs two confirmations — "
                      "confirm once, then confirm again ('are you sure?')"},
            status_code=400)
    result = bots.delete_bot(_db(request), bot_id)
    if not result.get("ok"):
        code = 404 if "not found" in result["error"] else 400
        return JSONResponse({"error": result["error"]}, status_code=code)
    # Phase 5: the bot's browser sandbox (profile/logins/downloads)
    # goes with it — a deleted bot's logins must not resurrect if
    # the id is ever reused. Chats already moved to main above.
    result["sandbox"] = browser.delete_bot_sandbox(
        _settings(request), bot_id)
    return result


# --- Phase 6: team playbooks (one Markdown file) ---------------------------
# Export the whole setup (bots + skills + automations) as one
# Markdown file; import is preview -> confirm + plan_hash -> apply.
# Nothing overwrites silently, automations land disabled, and no
# secret ever travels in the file (see playbook.py).

playbook_router = APIRouter()


class PlaybookImport(BaseModel):
    markdown: str
    plan_hash: str = ""
    confirm: bool = False


def _playbook_context(request: Request):
    """(installed model names or None, downloaded voice ids).
    Ollama unreachable = None: models are then kept as written,
    never cleared on a guess."""
    try:
        installed = {m.get("name", "")
                     for m in _adapter(request).list_models()
                     if isinstance(m, dict)}
        installed.discard("")
    except Exception:  # noqa: BLE001 — Ollama down is normal
        installed = None
    voices = set(local_voice.available_voices(
        _settings(request).data_dir))
    return installed, voices


@playbook_router.get("/api/playbook/export")
def export_playbook_endpoint(request: Request):
    markdown = playbook.export_playbook(
        _db(request), request.app.state.skills)
    audit.log_event(_db(request), actor=access.request_actor(request),
                    kind="playbook", action="export",
                    target="dot-playbook", detail="", status="ok")
    return {"ok": True, "filename": "dot-playbook.md",
            "markdown": markdown}


@playbook_router.post("/api/playbook/preview")
def preview_playbook_endpoint(body: PlaybookImport, request: Request):
    installed, voices = _playbook_context(request)
    return playbook.preview_import(
        _db(request), body.markdown, request.app.state.skills,
        installed_models=installed, downloaded_voices=voices)


@playbook_router.post("/api/playbook/apply")
def apply_playbook_endpoint(body: PlaybookImport, request: Request):
    if not body.confirm:
        return {"ok": False,
                "error": "preview first, then confirm the apply — "
                         "nothing imports without your approval"}
    installed, voices = _playbook_context(request)
    return playbook.apply_import(
        _db(request), body.markdown, body.plan_hash,
        request.app.state.skills,
        installed_models=installed, downloaded_voices=voices)


class ToolRequest(BaseModel):
    tool: str
    args: dict = {}


tools_router = APIRouter()


@tools_router.post("/api/tools/run")
def run_tool_endpoint(body: ToolRequest, request: Request):
    # Multi-user Lock 2: member ke liye owner-only tool = 404.
    # (Middleware member ko yahan tak aane bhi nahi deta; dusri deewar.)
    denied = multiuser.gate_tool_request(request, body.tool, body.args)
    if denied is not None:
        return denied
    return tools.run_tool(
        _db(request), _settings(request), body.tool, body.args,
        actor=access.request_actor(request),
    )


@tools_router.get("/api/living")
def living_status(request: Request):
    """What is running right now — worked out from the live sources."""
    return living.status(_settings(request), request.app.state.runs,
                         db=_db(request))


@tools_router.post("/api/kill")
def kill_switch(request: Request):
    """Stop everything: chat runs, browser tasks, commands, the browser
    window, holds. Reports what it stopped."""
    return living.kill_switch(_settings(request), request.app.state.runs,
                              db=_db(request))


class GoalStartRequest(BaseModel):
    goal: dict


class GoalIdRequest(BaseModel):
    goal_id: str
    retry_external: bool = False


class GoalAnswerRequest(BaseModel):
    text: str


def _start_goal_thread(request: Request, fn):
    """Run a goal in the background; errors land in the goal's own
    state and audit rows, never in a crashed thread."""
    t = threading.Thread(target=fn, daemon=True, name="goal-runner")
    t.start()
    return t


def _launch_goal(request: Request, goal: dict):
    errs = goal_runner.validate_goal(goal)
    if errs:
        return JSONResponse({"ok": False, "errors": errs}, status_code=422)
    if goal_runner.active_goal_id():
        return JSONResponse(
            {"ok": False, "error": "a goal is already running"},
            status_code=409)
    db, settings = _db(request), _settings(request)
    runner = goal_runner.GoalRunner(
        settings, db, goal_runner.agent_executor(
            db, settings, _adapter(request)))
    box: dict = {}
    started = threading.Event()

    def go():
        try:
            box["state"] = runner.run(goal)
        except goal_runner.GoalError as e:
            box["error"] = str(e)
        finally:
            started.set()
    _start_goal_thread(request, go)
    # Wait just long enough to know it started or was refused.
    for _ in range(50):
        if goal_runner.active_goal_id() or started.is_set():
            break
        time.sleep(0.01)
    if box.get("error"):
        return JSONResponse({"ok": False, "error": box["error"]},
                            status_code=409)
    return {"ok": True, "goal_id": goal["goal_id"]}


@tools_router.post("/api/goals")
def goals_start(body: GoalStartRequest, request: Request):
    """Start a goal (goal.json). One at a time."""
    return _launch_goal(request, body.goal)


class CustomerGoalRequest(BaseModel):
    goal_id: str
    max_mails: int = 5


@tools_router.post("/api/goals/customers")
def goals_customers(body: CustomerGoalRequest, request: Request):
    """Read the unread inbox (read-only), then start a goal that drafts
    replies and sends each one only on an approval card."""
    tri = customer_mail.triage(_settings(request), _db(request),
                               max_n=body.max_mails)
    if not tri.get("ok"):
        return JSONResponse({"ok": False, "error": tri.get("error")},
                            status_code=422)
    try:
        goal = customer_goal.make_customer_goal(body.goal_id, tri["items"])
    except customer_goal.CustomerGoalError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=422)
    return _launch_goal(request, goal)


@tools_router.get("/api/customers/triage")
def customers_triage(request: Request, max_n: int = 10):
    return customer_mail.triage(_settings(request), _db(request), max_n=max_n)


@tools_router.get("/api/customers/memory")
def customers_memory(request: Request, email: str = ""):
    return {"ok": True, "items": customer_mail.recall(_db(request), email)}


class WebsiteGoalRequest(BaseModel):
    goal_id: str
    site_dir: str
    brief: str
    expect: str = ""
    build_cmd: str | None = None
    deploy_cmd: str | None = None
    public_url: str | None = None


def _work_subdir(settings, raw: str) -> Path:
    """A folder inside the work folder; never the work folder itself and
    never the app's own data folder."""
    site = Path(raw).expanduser()
    if not site.is_absolute():
        site = settings.workdir / site
    site = site.resolve()
    work = Path(settings.workdir).resolve()
    data = Path(settings.data_dir).resolve()
    if not site.is_relative_to(work) or site == work \
            or site.is_relative_to(data):
        raise ValueError("the folder must be inside the work folder")
    return site


@tools_router.post("/api/goals/website")
def goals_website(body: WebsiteGoalRequest, request: Request):
    """Start a "build a website" goal."""
    try:
        site = _work_subdir(_settings(request), body.site_dir)
        goal = site_goal.make_site_goal(
            body.goal_id, str(site), body.brief, expect=body.expect,
            build_cmd=body.build_cmd, deploy_cmd=body.deploy_cmd,
            public_url=body.public_url)
    except (site_goal.SiteGoalError, OSError, ValueError) as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]},
                            status_code=422)
    return _launch_goal(request, goal)


class AdGoalRequest(BaseModel):
    goal_id: str
    out_dir: str
    brief: str
    platform: str


@tools_router.post("/api/goals/ads")
def goals_ads(body: AdGoalRequest, request: Request):
    """Start a "draft an ad plan" goal. Draft only: no spend, no launch."""
    try:
        out = _work_subdir(_settings(request), body.out_dir)
        goal = ad_goal.make_ad_goal(body.goal_id, str(out), body.brief,
                                    body.platform)
    except (ad_goal.AdGoalError, OSError, ValueError) as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]},
                            status_code=422)
    return _launch_goal(request, goal)


class AdValidateRequest(BaseModel):
    plan: dict


class AdBudgetRequest(BaseModel):
    goal_id: str = "_no_goal"
    cents: int


@tools_router.post("/api/ads/validate")
def ads_validate(body: AdValidateRequest):
    return ad_plan.validate(body.plan)


@tools_router.post("/api/ads/budget-check")
def ads_budget_check(body: AdBudgetRequest, request: Request):
    """Dry run against the Phase B caps. Reserves nothing."""
    return ad_plan.budget_check(_settings(request), body.goal_id, body.cents)


@tools_router.get("/api/goals")
def goals_list(request: Request, limit: int = 30):
    """Saved goals, newest first (read-only) — the Goals page list."""
    return {"goals": goal_list.list_goals(_settings(request), limit=limit)}


@tools_router.get("/api/goals/active")
def goals_active(request: Request, goal_id: str | None = None):
    gid = goal_id or goal_runner.active_goal_id()
    if not gid:
        return {"active": None, "state": None}
    try:
        state = goal_runner.load_state(_settings(request), gid)
    except goal_runner.GoalError:
        return {"active": goal_runner.active_goal_id(), "state": None}
    return {"active": goal_runner.active_goal_id(), "state": state}


@tools_router.post("/api/goals/stop")
def goals_stop(request: Request):
    r = goal_runner.live_runner()
    if r is None:
        return {"ok": False, "error": "no goal is running"}
    r.stop()
    return {"ok": True}


@tools_router.post("/api/goals/message")
def goals_message(body: GoalAnswerRequest, request: Request):
    """AUTONOMY A2: 'rok do' halt+save, 'aage chalao' resume signal,
    koi aur message = yield (task pause, jawab pehle)."""
    r = goal_runner.live_runner()
    if r is None:
        return {"ok": False, "error": "no goal is running"}
    return {"ok": True, "action": r.user_message(body.text)}


@tools_router.post("/api/goals/answer")
def goals_answer(body: GoalAnswerRequest, request: Request):
    r = goal_runner.live_runner()
    if r is None:
        return {"ok": False, "error": "no goal is waiting"}
    r.answer(body.text)
    return {"ok": True}


@tools_router.post("/api/goals/resume")
def goals_resume(body: GoalIdRequest, request: Request):
    if goal_runner.active_goal_id():
        return JSONResponse(
            {"ok": False, "error": "a goal is already running"},
            status_code=409)
    db, settings = _db(request), _settings(request)
    try:
        goal_runner.load_state(settings, body.goal_id)
    except goal_runner.GoalError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
    runner = goal_runner.GoalRunner(
        settings, db, goal_runner.agent_executor(
            db, settings, _adapter(request)))

    def go():
        with contextlib.suppress(goal_runner.GoalError):
            runner.resume(body.goal_id, retry_external=body.retry_external)
    _start_goal_thread(request, go)
    return {"ok": True, "goal_id": body.goal_id}


class GuardrailsRequest(BaseModel):
    changes: dict


@tools_router.get("/api/guardrails")
def guardrails_get(request: Request):
    """The caps, what is used today, and the approval mode."""
    return guardrails.get_state(_settings(request))


@tools_router.post("/api/guardrails")
def guardrails_set(body: GuardrailsRequest, request: Request):
    """The user's own switch for the caps and the mode (audited). No
    tool can reach this."""
    res = guardrails.set_limits(_settings(request), _db(request),
                                body.changes)
    if not res.get("ok"):
        return JSONResponse(res, status_code=422)
    return res


@tools_router.get("/api/shell/live")
def shell_live(run_id: str | None = None):
    """What the running command has printed so far (no id = latest)."""
    return shell_run.live(run_id)


@tools_router.post("/api/shell/cancel")
def shell_cancel(body: dict | None = None):
    """Stop the running command (and everything it started)."""
    run_id = (body or {}).get("run_id")
    return {"cancelled": shell_run.cancel(
        str(run_id) if run_id else None)}


@tools_router.get("/api/browser/takeover")
def browser_takeover_status(request: Request):
    """Is the browser held for the user (login / CAPTCHA / payment)?"""
    return takeover.status(_settings(request), browser.resolve_bot_id(None))


@tools_router.post("/api/browser/takeover/done")
def browser_takeover_done(request: Request):
    """The user finished taking over: fresh snapshot + diff, release
    only when the wall is really gone."""
    out = takeover.release_now(_settings(request),
                               browser.resolve_bot_id(None))
    return {k: out.get(k) for k in ("ok", "released", "note", "changes")}


audit_router = APIRouter()


@audit_router.get("/api/audit")
def get_audit(limit: int = 100, offset: int = 0, request: Request = None):
    db = _db(request)
    return {"events": audit.list_events(db, limit=limit, offset=offset),
            "total": audit.count_events(db)}


@audit_router.get("/api/audit/guard")
def get_guard_report(request: Request, day: str | None = None):
    """Guard fires for one UTC day, by turn type. A fire on a
    THINKING turn is a bug: red_line is true."""
    if day is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return {"error": "day must be YYYY-MM-DD"}
    return guard_pipeline.daily_report(_db(request), day)


skills_router = APIRouter()


@skills_router.get("/api/skills")
def list_skills(request: Request):
    registry = request.app.state.skills
    return {"skills": [
        {"name": s.name, "description": s.description, "tools": s.tools}
        for s in (registry[name] for name in skills.STARTER_SKILLS if name in registry)
    ]}


@skills_router.get("/api/skills/{skill_name}")
def get_skill(skill_name: str, request: Request):
    skill = request.app.state.skills.get(skill_name)
    if skill is None:
        return {"error": f"unknown skill: {skill_name}"}
    return skill.public()


# --- P2: claim-level citations ---------------------------------------
# Verified citations saved per run (the run registry is in-memory, so
# the database is what lets the UI open an excerpt after a restart),
# plus resolving one passage ID to its real excerpt. A citation is
# verified only when the model cited an ID the tools returned in that
# run; the routes never invent one.

citations_router = APIRouter()


@citations_router.get("/api/chat/runs/{run_id}/citations")
def get_run_citations_endpoint(run_id: str, request: Request):
    return {
        "run_id": run_id,
        "citations": citations.get_run_citations(_db(request), run_id),
    }


@citations_router.get("/api/citations/{passage_id}")
def get_citation_endpoint(passage_id: str, request: Request):
    found = citations.get_citation(_db(request), passage_id)
    if found is None:
        return JSONResponse(
            {"error": f"passage {passage_id} not found"}, status_code=404)
    return {"citation": found}


# --- Phase 4: browser ------------------------------------------------------
# The isolated browser worker (Playwright/Chromium, separate process).
# Status is read-only; close stops the worker (audited, actor "user").
# Lane K: screenshot (4.5) saves a PNG of the open page for the user
# to see; watch (5.3) makes the browser window visible so the user
# can watch Dot work; ask (5.5) answers a question about the page
# open right now, from its real text.

browser_router = APIRouter()


def _browser_bot_or_404(request: Request, bot_id: str | None):
    """Phase 5: resolve ?bot_id= for browser endpoints. Default
    main; an unknown bot is a 404, never a silent main fallback."""
    bot = (bot_id or "main").strip() or "main"
    if bots.get_bot(_db(request), bot) is None:
        return None, JSONResponse(
            {"ok": False, "error": f"bot {bot} not found"},
            status_code=404)
    return bot, None


@browser_router.get("/api/browser/status")
def get_browser_status(request: Request, bot_id: str | None = None):
    bot, error = _browser_bot_or_404(request, bot_id)
    if error is not None:
        return error
    return browser.browser_status(_settings(request), bot_id=bot)


@browser_router.post("/api/browser/close")
def close_browser_endpoint(request: Request, bot_id: str | None = None):
    bot, error = _browser_bot_or_404(request, bot_id)
    if error is not None:
        return error
    return browser.close_browser(_db(request), _settings(request),
                                 bot_id=bot)


class WatchRequest(BaseModel):
    headed: bool = True
    bot_id: str | None = None


@browser_router.post("/api/browser/watch")
def watch_browser_endpoint(body: WatchRequest, request: Request):
    """Make this bot's browser visible (headed=True, a real
    Chromium window the user can watch) or headless again. A
    running browser restarts when its mode changes, and the reply
    says the open page was lost. On a machine with no desktop the
    headed start fails honestly."""
    bot, error = _browser_bot_or_404(request, body.bot_id)
    if error is not None:
        return error
    return browser.ensure_headed(_settings(request), bool(body.headed),
                                 bot_id=bot)


@browser_router.post("/api/browser/screenshot")
def take_browser_screenshot(request: Request, bot_id: str | None = None):
    """Screenshot the page open in this bot's browser. Returns
    metadata (filename, size, page URL/title, bot_id) — the PNG is
    saved on disk and served back through
    GET /api/browser/screenshots/{name}."""
    bot, error = _browser_bot_or_404(request, bot_id)
    if error is not None:
        return error
    with browser.bot_scope(bot):
        out = screenshots.capture_browser_screenshot(
            _db(request), _settings(request))
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    return out


@browser_router.get("/api/browser/screenshots")
def list_browser_screenshots(request: Request):
    return {"screenshots": screenshots.list_screenshots(
        _settings(request))}


@browser_router.get("/api/browser/screenshots/{name}")
def get_browser_screenshot(name: str, request: Request):
    from fastapi.responses import FileResponse

    target = screenshots.resolve_screenshot(_settings(request), name)
    if target is None:
        return JSONResponse(
            {"error": f"screenshot {name} not found"}, status_code=404)
    return FileResponse(str(target), media_type="image/png",
                        filename=name)


@browser_router.post("/api/screen/screenshot")
def take_screen_screenshot(request: Request):
    """Screenshot the whole desktop (Windows only, lane K 4.6).
    On Linux the reply is an honest error — there is no Windows
    desktop here to capture."""
    out = screenshots.capture_screen(_settings(request))
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    audit.log_event(_db(request), actor=access.request_actor(request),
                    kind="screenshot", action="screen", target="",
                    detail=f"file={out['filename']} ({out['bytes']} bytes)",
                    status="ok")
    return out


class BrowserAskRequest(BaseModel):
    question: str
    bot_id: str | None = None


@browser_router.post("/api/browser/ask")
async def ask_about_current_page(body: BrowserAskRequest, request: Request):
    """Chat with the current page (lane K, 5.5): ask Dot about the
    page open in the browser right now. The page text is read live
    and given to the model with the question — the answer comes from
    that text, and says so when the page has nothing on it. No
    browser is open, or the page is empty, is an honest error, never
    an invented answer."""
    question = (body.question or "").strip()
    if not question:
        return JSONResponse({"error": "question is empty"}, status_code=400)
    bot, error = _browser_bot_or_404(request, body.bot_id)
    if error is not None:
        return error
    page = browser.read_page(_db(request), _settings(request),
                             bot_id=bot)
    if not page.get("ok"):
        return JSONResponse(
            {"error": "no page is open in the browser — open one first"},
            status_code=400)
    text = (page.get("text") or "").strip()
    if not text:
        return JSONResponse(
            {"error": "the open page has no readable text to ask about"},
            status_code=400)
    message = (
        "The user is asking about the web page open in the browser "
        f"right now: {page.get('url', '')} — {page.get('title', '')}.\n"
        f"Page text:\n{text[:4000]}\n\n"
        f"Question: {question}\n"
        "Answer from the page text above. If the page does not say, "
        "say so plainly — do not guess.")
    result = await agent.run_chat_async(
        _db(request), _settings(request), _adapter(request), message,
        actor=access.request_actor(request),
        bot=bots.get_bot(_db(request), bot))
    if result.get("status") == "failed":
        return JSONResponse(
            {"error": str(result.get("reply", "the model could not be reached"))},
            status_code=502)
    return {"ok": True, "reply": result.get("reply", ""),
            "url": page.get("url", ""), "title": page.get("title", ""),
            "conversation_id": result.get("conversation_id")}


# --- Phase 5: owner setup + device pairing ------------------------------
# First-run owner setup: one row, stored locally, never sent anywhere.
# The status endpoint is public (the setup screen and the pairing page
# both need it); creating or changing the owner is local-only — only
# the desktop on this machine may claim ownership of the app.
# Device pairing: off by default, the owner turns it on from the
# desktop, generates a one-time code, the phone scans the QR and claims
# the code. The plain code and the plain device token are never written
# to the audit log or the database — only their hashes are stored.

setup_router = APIRouter()


class OwnerCreate(BaseModel):
    name: str
    default_model: str | None = None


class OwnerUpdate(BaseModel):
    name: str | None = None
    default_model: str | None = None


def _apply_model(request: Request, model: str) -> None:
    """Use a (new) default model right away, no restart needed."""
    settings = _settings(request)
    settings.model = model
    adapter = _adapter(request)
    if hasattr(adapter, "model"):
        adapter.model = model


@setup_router.get("/api/setup/status")
def get_setup_status(request: Request):
    owner = pairing.get_owner(_db(request))
    # Phase 0: this path is public (the pairing page reads it), so a
    # stranger learns only that setup is done — never the owner's
    # name or settings. The full owner row is for an authenticated
    # caller (desktop token, session or device) only.
    if access.request_auth_kind(request) is None:
        return {"setup_done": owner is not None, "owner": None}
    return {
        "setup_done": owner is not None,
        "owner": owner,
    }


@setup_router.post("/api/setup/owner")
def create_owner(body: OwnerCreate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "owner setup is only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = pairing.setup_owner(
        db, body.name, body.default_model or _settings(request).model)
    if not result.get("ok"):
        return result
    owner = result["owner"]
    _apply_model(request, owner["default_model"])
    audit.log_event(db, actor="user", kind="setup", action="owner",
                    target=owner["name"],
                    detail=f"default model {owner['default_model']}", status="ok")
    return result


@setup_router.put("/api/setup/owner")
def update_owner_endpoint(body: OwnerUpdate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "owner changes are only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = pairing.update_owner(db, name=body.name, default_model=body.default_model)
    if not result.get("ok"):
        return result
    owner = result["owner"]
    _apply_model(request, owner["default_model"])
    audit.log_event(db, actor="user", kind="setup", action="owner_update",
                    target=owner["name"],
                    detail=f"default model {owner['default_model']}", status="ok")
    return result


# --- Profile pane ----------------------------------------------------------
# The owner's own settings: display name, default model, language,
# and rotating the per-install desktop token (the repo has no PIN —
# the desktop token IS the credential, so rotation is the "change
# PIN"). Reads are open to any authenticated caller (the pane needs
# them); writes are desktop-only, like the owner endpoints. Nothing
# here ever returns a secret value.

profile_router = APIRouter()


class ProfileUpdate(BaseModel):
    name: str | None = None
    default_model: str | None = None
    language: str | None = None
    # Dot v2 chat table-stakes: the user's own instructions for how
    # Dot should answer, and the name Dot goes by. Both are stored
    # locally and read by the agent loop on every turn.
    custom_instructions: str | None = None
    persona_name: str | None = None


@profile_router.get("/api/profile")
def get_profile_endpoint(request: Request):
    db = _db(request)
    settings = _settings(request)
    data = profile.get_profile(db)
    # The brief's Profile screen also shows where Dot lives: the
    # local address and the data folder on this PC.
    data["local_address"] = settings.base_url
    data["data_dir"] = str(settings.data_dir)
    data["app"] = "ora-dot"
    return data


@profile_router.put("/api/profile")
def update_profile_endpoint(body: ProfileUpdate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "profile changes are only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = profile.update_profile(
        db, name=body.name, default_model=body.default_model,
        language=body.language,
        custom_instructions=body.custom_instructions,
        persona_name=body.persona_name)
    if not result.get("ok"):
        return result
    updated = result["profile"]
    if updated["owner"] is not None:
        _apply_model(request, updated["owner"]["default_model"])
    # Same extra fields as GET, so the PUT response is a full profile.
    settings = _settings(request)
    updated["local_address"] = settings.base_url
    updated["data_dir"] = str(settings.data_dir)
    updated["app"] = "ora-dot"
    audit.log_event(db, actor="user", kind="setup", action="profile_update",
                    target=updated["owner"]["name"] if updated["owner"] else "",
                    detail=f"default model {updated['owner']['default_model']}, "
                           f"language {updated['language']}"
                           if updated["owner"] else "not set up",
                    status="ok")
    return result


@profile_router.post("/api/profile/rotate-token")
def rotate_token_endpoint(request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "rotating the desktop token is only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    settings = _settings(request)
    if not access.rotate_desktop_token(settings.data_dir):
        return JSONResponse(
            {"ok": False, "error": "could not write the new desktop token"},
            status_code=500,
        )
    # The token value is never in the response, the log, or anywhere
    # else — only the fact that it changed.
    audit.log_event(db, actor="user", kind="setup",
                    action="desktop_token_rotated",
                    target="", detail="desktop token rotated from Profile",
                    status="ok")
    return {"ok": True}


# --- Settings -----------------------------------------------------------
# Settings gear (presentation guide spec 12): the six Settings pages
# read/write here. GET is open to the desktop and paired devices
# (read-only values); PUT and erase-all are desktop-only, like the
# profile endpoints. Erase-all is the dangerous setting at the
# bottom of Settings → Privacy (guide feature 11: delete-all = type
# the name) — the typed name must be the owner's display name, and
# one wrong name refuses with nothing deleted.

settings_router = APIRouter()


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notifications_enabled: bool | None = None
    quiet_hours: bool | None = None
    notify_long_tasks: bool | None = None


class EraseAllRequest(BaseModel):
    confirm_name: str = ""


@settings_router.get("/api/settings")
def get_settings_endpoint(request: Request):
    return {"settings": app_settings.get_app_settings(_db(request))}


@settings_router.put("/api/settings")
def update_settings_endpoint(body: SettingsUpdate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "settings can only be changed on this computer"},
            status_code=403,
        )
    db = _db(request)
    patch = {
        k: v
        for k, v in body.model_dump().items()
        if v is not None
    }
    if not patch:
        return {"ok": True, "settings": app_settings.get_app_settings(db)}
    result = app_settings.update_app_settings(db, patch)
    if not result.get("ok"):
        return JSONResponse(result, status_code=400)
    audit.log_event(db, actor="user", kind="setup", action="settings_update",
                    target=",".join(sorted(patch)),
                    detail=",".join(
                        f"{k}={result['settings'][k]}" for k in sorted(patch)),
                    status="ok")
    return result


@settings_router.post("/api/settings/erase-all")
def erase_all_endpoint(body: EraseAllRequest, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "erasing data is only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    expected = app_settings.erase_confirmation_name(db)
    if expected is None:
        return JSONResponse(
            {"ok": False, "error": "set up an owner first"},
            status_code=400)
    if body.confirm_name != expected:
        audit.log_event(db, actor="user", kind="setup",
                        action="erase_all_denied",
                        target="", detail="typed name did not match the owner",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "type the owner's name exactly to erase everything"},
            status_code=400)
    deleted = app_settings.erase_all_user_data(
        db, _settings(request).data_dir)
    total = sum(deleted.values())
    audit.log_event(db, actor="user", kind="setup", action="erase_all",
                    target="", detail=f"erased {total} rows: " + ", ".join(
                        f"{k}={v}" for k, v in sorted(deleted.items()) if v),
                    status="ok")
    return {"ok": True, "deleted": deleted}


# Autonomy Pack A0: modes + hard gates + caps + kill switch.
# Lanes abhi band hain (flags OFF) — ye sirf settings infra hai.
class AutonomyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str | None = None
    kill_switch: bool | None = None
    caps: dict | None = None


@settings_router.get("/api/autonomy/settings")
def get_autonomy_endpoint(request: Request):
    return {"settings": autonomy.get_settings(_db(request)),
            "hard_gates": autonomy.HARD_GATES,
            "modes": list(autonomy.MODES)}


@settings_router.get("/api/autonomy/digest")
def get_autonomy_digest_endpoint(request: Request):
    """§6 daily digest base — auto-ops, breaker, undo-window,
    evidence-tier label. Read-only; lanes flags OFF hi rehte hain."""
    from .. import autonomy_wiring
    root = Path(_settings(request).data_dir) / "autonomy"
    return {"digest": autonomy_wiring.daily_digest(_db(request), root)}


@settings_router.put("/api/autonomy/settings")
def update_autonomy_endpoint(body: AutonomyUpdate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "autonomy settings can only be changed on this computer"},
            status_code=403,
        )
    db = _db(request)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    result = autonomy.update_settings(db, patch)
    if not result.get("ok"):
        return JSONResponse(result, status_code=400)
    audit.log_event(db, actor="user", kind="setup",
                    action="autonomy_settings_update",
                    target=",".join(sorted(patch)),
                    detail=",".join(sorted(patch)), status="ok")
    return result


pairing_router = APIRouter()


class PairingEnable(BaseModel):
    enabled: bool


class PairingClaim(BaseModel):
    code: str
    device_name: str


@pairing_router.get("/api/pairing/status")
def get_pairing_status(request: Request):
    return pairing.pairing_status(_db(request))


@pairing_router.post("/api/pairing/enable")
def enable_pairing(body: PairingEnable, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "pairing can only be changed on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = pairing.set_pairing_enabled(db, body.enabled)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="pairing",
                    action="enable" if body.enabled else "disable",
                    target="", detail="", status="ok")
    return result


@pairing_router.post("/api/pairing/code")
def create_code(request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "pairing codes are only created on this computer"},
            status_code=403,
        )
    db = _db(request)
    settings = _settings(request)
    result = pairing.create_pairing_code(db)
    if not result.get("ok"):
        return result
    # The plain code goes back to the desktop only, to show in the QR.
    # It is never written to the audit log.
    audit.log_event(db, actor="user", kind="pairing", action="code",
                    target="", detail="pairing code created, 10-minute life",
                    status="ok")
    return {
        "ok": True,
        "code": result["code"],
        "expires_at": result["expires_at"],
        "pairing_url": f"{settings.base_url}/pair?code={result['code']}",
    }


def _claim_client_ip(request: Request) -> str:
    """Caller IP for the claim rate limit. Behind the Cloudflare
    Tunnel every request lands from loopback, so the real address is
    in CF-Connecting-IP / X-Forwarded-For. A LAN caller could spoof
    those headers to dodge the per-IP limit — the global backstop in
    sessions.claim_rate_status still bounds total guessing."""
    for header in ("cf-connecting-ip", "x-forwarded-for"):
        value = (request.headers.get(header) or "").split(",")[0].strip()
        if value:
            return value
    return request.client.host if request.client else "unknown"


@pairing_router.post("/api/pairing/claim")
def claim_code(body: PairingClaim, request: Request):
    db = _db(request)
    ip = _claim_client_ip(request)
    # Chunk 2 brute-force limit: checked before the code is looked at,
    # so a locked-out guesser learns nothing and burns nothing.
    rate = sessions.claim_rate_status(db, ip)
    if not rate["allowed"]:
        audit.log_event(db, actor="pairing", kind="auth",
                        action="claim_rate_limited",
                        target="/api/pairing/claim",
                        detail="too many failed pairing attempts",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "too many failed attempts — try again later",
             "retry_after_seconds": rate["retry_after_seconds"]},
            status_code=429,
            headers={"Retry-After": str(rate["retry_after_seconds"])})
    result = pairing.claim_pairing_code(db, body.code, body.device_name)
    sessions.record_claim_attempt(db, ip, success=bool(result.get("ok")))
    if not result.get("ok"):
        # 10.5: a failed claim leaves a trace — never the code tried.
        audit.log_event(db, actor="pairing", kind="auth",
                        action="claim_denied", target="/api/pairing/claim",
                        detail="wrong, used, or expired code", status="denied")
        return result
    device = result["device"]
    audit.log_event(db, actor="user", kind="pairing", action="claim",
                    target=device["name"], detail="", status="ok")
    # Chunk 2: the browser gets a 90-day server-side session cookie
    # (sliding, 1-year absolute cap, revocable) instead of the raw
    # device token. The device token in the JSON stays for
    # non-browser clients.
    created = sessions.create_session(
        db, device["id"],
        user_agent=request.headers.get("user-agent", ""))
    response = JSONResponse(result)
    if created.get("ok"):
        secure = access.is_https_request(request, _settings(request))
        response.set_cookie(
            sessions.SESSION_COOKIE, created["token"],
            **sessions.cookie_kwargs(secure=secure))
        # Phase 0 CSRF: a fresh double-submit token with the new
        # session, so the phone's first state-changing POST can
        # echo it (access.py checks cookie == x-csrf-token header).
        response.set_cookie(
            access.CSRF_COOKIE, secrets.token_urlsafe(32),
            max_age=sessions.SESSION_TTL_DAYS * 24 * 60 * 60,
            httponly=False, samesite="lax", path="/", secure=secure)
    return response


@pairing_router.get("/api/pairing/devices")
def list_paired_devices(request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"error": "device list is only visible on this computer"},
            status_code=403,
        )
    # Chunk 2: each device carries its sessions (last seen, expiry)
    # so the desktop list can show and revoke the right one.
    return {"devices": sessions.list_device_sessions(_db(request))}


@pairing_router.post("/api/pairing/devices/{device_id}/revoke")
def revoke_paired_device(device_id: int, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "devices can only be revoked on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = pairing.revoke_device(db, device_id)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="pairing", action="revoke",
                    target=result["device"]["name"], detail="", status="ok")
    return result


@pairing_router.post("/api/pairing/sessions/{session_id}/revoke")
def revoke_paired_session(session_id: int, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": "sessions can only be revoked on this computer"},
            status_code=403,
        )
    db = _db(request)
    result = sessions.revoke_session(db, session_id)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="pairing",
                    action="session_revoke", target=str(session_id),
                    detail="", status="ok")
    return result


@pairing_router.post("/api/session/logout")
def session_logout(request: Request):
    """Log this browser out: revoke its session and clear the cookie.
    The device itself stays paired (header-token clients unaffected);
    re-pairing is only needed after the 1-year cap or a revoke."""
    db = _db(request)
    session = getattr(request.state, "session", None)
    if session is not None:
        sessions.revoke_session(db, session["session_id"])
        audit.log_event(db, actor=access.request_actor(request),
                        kind="pairing", action="logout", target="",
                        detail="", status="ok")
    response = JSONResponse({"ok": True})
    response.delete_cookie(sessions.SESSION_COOKIE, path="/")
    response.delete_cookie(access.DEVICE_COOKIE, path="/")
    response.delete_cookie(access.CSRF_COOKIE, path="/")
    return response


@pairing_router.get("/pair", response_class=HTMLResponse)
def pairing_page(request: Request):
    return pairing.PAIRING_PAGE_HTML


# --- Phase 3: memory -----------------------------------------------------
# User-approved local memory. The user adds items directly (approved),
# the model only proposes (the ``remember`` tool) and the user approves
# them here. Every write is an audit event (actor "user").

memory_router = APIRouter()


class MemoryCreate(BaseModel):
    key: str
    kind: str
    content: str
    approved: bool = False


@memory_router.get("/api/memory")
def list_memory(status: str | None = None, request: Request = None):
    try:
        return {"memory": memory.list_memory(_db(request), status)}
    except ValueError as e:
        return {"error": str(e)}


@memory_router.post("/api/memory")
def create_memory(body: MemoryCreate, request: Request):
    result = memory.propose_memory(
        _db(request), body.key, body.kind, body.content, approved=body.approved)
    if not result.get("ok"):
        return result
    item = result["item"]
    audit.log_event(_db(request), actor="user", kind="memory",
                    action="approve" if item["status"] == "approved" else "propose",
                    target=item["key"], detail=f"content_chars={len(item['content'])}", status="ok")
    memory_gate.open_approval(_db(request), item, _settings(request))
    return result


@memory_router.post("/api/memory/{item_id}/approve")
def approve_memory(item_id: int, request: Request):
    result = memory.approve_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    memory_gate.approved(_db(request), item_id)
    audit.log_event(_db(request), actor="user", kind="memory", action="approve",
                    target=item["key"], detail=f"content_chars={len(item['content'])}", status="ok")
    return result


@memory_router.delete("/api/memory/{item_id}")
def delete_memory(item_id: int, request: Request):
    result = memory.delete_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    # A PROPOSED item that is deleted was rejected; an approved one is forgotten.
    was_proposal = item["status"] == "proposed"
    memory_gate.rejected(_db(request), item_id)
    audit.log_event(_db(request), actor="user", kind="memory",
                    action="reject" if was_proposal else "delete",
                    target=item["key"], detail=f"content_chars={len(item['content'])}", status="ok")
    return result


# --- Phase 3: documents --------------------------------------------------
# The document store. Managed documents live in <data_dir>/documents/;
# registered ones point at an existing file and are never deleted.

documents_router = APIRouter()


class DocumentCreate(BaseModel):
    title: str
    content: str | None = None
    path: str | None = None


class DocumentUpdate(BaseModel):
    title: str | None = None
    content: str | None = None


@documents_router.get("/api/documents")
def list_documents(q: str | None = None, request: Request = None):
    db = _db(request)
    if q:
        return {"documents": documents.search_documents(db, q)}
    return {"documents": documents.list_documents(db)}


@documents_router.post("/api/documents")
def create_document(body: DocumentCreate, request: Request):
    db = _db(request)
    settings = _settings(request)
    if body.path:
        result = documents.register_document(db, settings, body.title, body.path)
    else:
        result = documents.create_document(
            db, settings, body.title, body.content or "")
    if not result.get("ok"):
        return result
    doc = result["document"]
    audit.log_event(db, actor="user", kind="document",
                    action="register" if body.path else "create",
                    target=doc["title"], detail=doc["path"], status="ok")
    return result


class DocumentUpload(BaseModel):
    """POST /api/documents/upload — only these two fields are read."""
    filename: str
    content_base64: str


@documents_router.post("/api/documents/upload")
def upload_document_endpoint(body: DocumentUpload, request: Request):
    """Text or PDF, max 10 MB (documents_upload.py). Registered above
    /api/documents/{doc_id} so 'upload' is never read as an id."""
    db = _db(request)
    result = documents_upload.upload_document(
        db, _settings(request), body.filename, body.content_base64)
    if not result.get("ok"):
        return result
    doc = result["document"]
    # Content-free audit: the title and size only, never the text.
    audit.log_event(db, actor=access.request_actor(request), kind="document",
                    action="upload", target=doc["title"],
                    detail=f"chars={len(doc.get('content') or '')}",
                    status="ok")
    return result


class ImageAttachmentUpload(BaseModel):
    """POST /api/chat/image-attachment — chat image bytes, base64."""
    filename: str
    content_base64: str


@chat_router.post("/api/chat/image-attachment")
def chat_image_attachment_endpoint(body: ImageAttachmentUpload,
                                   request: Request):
    """Vision link (2026-12-16): attached/camera photo ke bytes PC
    par <data_dir>/attachments/ me save hote hain, taaki
    vision_read_image tool use padh sake. Pehle bytes browser se
    bahar jate hi nahi the ("cannot see images yet"). Owner-only:
    member turn owner ke PC par kuch save nahi karta (G1)."""
    member_ctx = multiuser.member_ctx_for_request(request)
    if member_ctx and member_ctx.get("role") != "owner":
        return JSONResponse(
            {"ok": False,
             "error": "image attachments are owner-only on this Dot"},
            status_code=403)
    from ..vision import chat_link

    result = chat_link.save_image_attachment(
        _settings(request), body.filename, body.content_base64)
    if result.get("ok"):
        # Content-free audit: naam + size, kabhi image bytes nahi.
        audit.log_event(
            _db(request), actor=access.request_actor(request),
            kind="chat", action="image_attachment",
            target=result["name"],
            detail=f"bytes={result['size']}", status="ok")
    return result


@documents_router.get("/api/documents/{doc_id}")
def get_document(doc_id: int, request: Request):
    doc = documents.get_document(_db(request), doc_id)
    if doc is None:
        return {"error": f"document {doc_id} not found"}
    return {"document": doc}


@documents_router.put("/api/documents/{doc_id}")
def update_document(doc_id: int, body: DocumentUpdate, request: Request):
    result = documents.update_document(
        _db(request), _settings(request), doc_id,
        title=body.title, content=body.content)
    if not result.get("ok"):
        return result
    doc = result["document"]
    audit.log_event(_db(request), actor="user", kind="document", action="update",
                    target=doc["title"], detail=doc["path"], status="ok")
    return result


@documents_router.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int, request: Request):
    result = documents.delete_document(_db(request), _settings(request), doc_id)
    if not result.get("ok"):
        return result
    doc = result["document"]
    audit.log_event(_db(request), actor="user", kind="document", action="delete",
                    target=doc["title"], detail=doc["path"], status="ok")
    return result


# --- Phase 3: notes ------------------------------------------------------
# Notes and project knowledge the skills can read and write.

notes_router = APIRouter()


class NoteCreate(BaseModel):
    title: str
    body: str = ""
    tags: str = ""


class NoteUpdate(BaseModel):
    title: str | None = None
    body: str | None = None
    tags: str | None = None


@notes_router.get("/api/notes")
def list_notes(q: str | None = None, request: Request = None):
    db = _db(request)
    if q:
        return {"notes": notes.search_notes(db, q)}
    return {"notes": notes.list_notes(db)}


@notes_router.post("/api/notes")
def create_note(body: NoteCreate, request: Request):
    result = notes.create_note(_db(request), body.title, body.body, body.tags)
    if not result.get("ok"):
        return result
    note = result["note"]
    audit.log_event(_db(request), actor="user", kind="note", action="create",
                    target=note["title"], detail=f"body_chars={len(note['body'])}", status="ok")
    return result


@notes_router.get("/api/notes/{note_id}")
def get_note(note_id: int, request: Request):
    note = notes.get_note(_db(request), note_id)
    if note is None:
        return {"error": f"note {note_id} not found"}
    return {"note": note}


@notes_router.put("/api/notes/{note_id}")
def update_note(note_id: int, body: NoteUpdate, request: Request):
    result = notes.update_note(
        _db(request), note_id,
        title=body.title, body=body.body, tags=body.tags)
    if not result.get("ok"):
        return result
    note = result["note"]
    audit.log_event(_db(request), actor="user", kind="note", action="update",
                    target=note["title"], detail=f"body_chars={len(note['body'])}", status="ok")
    return result


@notes_router.delete("/api/notes/{note_id}")
def delete_note(note_id: int, request: Request):
    result = notes.delete_note(_db(request), note_id)
    if not result.get("ok"):
        return result
    note = result["note"]
    audit.log_event(_db(request), actor="user", kind="note", action="delete",
                    target=note["title"], detail=f"body_chars={len(note['body'])}", status="ok")
    return result


# --- Dot v2: approvals -----------------------------------------------------
# The approval gate (Permission Model v2). A change proposed by the
# model sits here as a pending approval until the user clicks Approve
# — approving executes it at once and opens the 24-hour Undo window.
# A live delete takes two separate approvals. Every route is
# token-gated by the middleware like all other /api/ routes.

approvals_router = APIRouter()


@approvals_router.get("/api/approvals")
def list_approvals_endpoint(status: str | None = None, request: Request = None):
    return {"approvals": gates.list_approvals(
        _db(request), status, _settings(request))}


@approvals_router.get("/api/approvals/grants")
def list_grants_endpoint(request: Request):
    """Standing "don't ask again" grants, for the Approvals pane's
    revoke list. Each entry names the exact tool + target it covers.
    NOTE: this route must stay above /api/approvals/{approval_id} —
    FastAPI matches in registration order, and "grants" would
    otherwise be read as an approval id."""
    return {"grants": gates.list_standing_grants(_db(request))}


@approvals_router.delete("/api/approvals/grants")
def revoke_grant_endpoint(tool: str, target: str, request: Request):
    """Revoke one standing grant. After this, the exact action asks
    for approval again."""
    revoked = gates.revoke_standing_grant(_db(request), tool, target)
    if not revoked:
        return JSONResponse(
            {"error": "no such standing grant"}, status_code=404)
    return {"ok": True}


@approvals_router.get("/api/approvals/{approval_id}")
def get_approval_endpoint(approval_id: int, request: Request):
    found = gates.get_approval(_db(request), approval_id, _settings(request))
    if found is None:
        return JSONResponse(
            {"error": f"approval {approval_id} not found"}, status_code=404)
    return {"approval": found}


def _bot_id_for_conversation(db, conversation_id) -> str:
    """Phase 5: which bot a conversation belongs to (main when
    unknown) — an approved action must run in the same bot's
    browser sandbox that proposed it."""
    if not conversation_id:
        return "main"
    row = db.query_one(
        "SELECT bot_id FROM conversations WHERE id = ?",
        (conversation_id,))
    return (row["bot_id"] if row is not None and row["bot_id"]
            else "main")


def _approval_executor(db, settings, actor, bot_id: str = "main"):
    """The function that runs an approved tool call, with the gate
    already satisfied — the approval itself is the authority. The
    gate carries the proposing bot, so the action lands in that
    bot's sandbox, not the main bot's."""
    def run(tool: str, args: dict) -> dict:
        return tools.run_tool(
            db, settings, tool, args, actor=actor,
            gate=gates.Gate(origin="approved", bot_id=bot_id))
    run.bot_id = bot_id
    return run


class ApproveRequest(BaseModel):
    """POST /api/approvals/{id}/approve body. credential_authorized
    is the user's explicit checkbox on the approval card — True only
    when the user ticked "allow using my login for this step". It is
    never set by the model; a missing body means False.
    hello_token is a one-time Windows Hello token (scope
    "approval"), issued by POST /api/hello/verify after the OS
    prompt passes. It is required — and the approval is refused
    without executing — whenever hello_approvals is switched on in
    Settings (hello.py). A missing body means no token.
    dont_ask_again is the user's explicit "Approve + don't ask this
    kind again" — it stores a standing grant for this exact tool +
    target, only when the execution succeeds and the tool is
    grantable (never deletes, shell, browser/GUI, credentials)."""
    credential_authorized: bool = False
    hello_token: str | None = None
    dont_ask_again: bool = False
    # "Approve for this task": later safe clicks/fills of the same run
    # on the same site run without a card (never submit/pay/delete,
    # shell, files or downloads). See task_grants.py.
    for_task: bool = False


@approvals_router.post("/api/approvals/{approval_id}/approve")
async def approve_approval_endpoint(approval_id: int, request: Request,
                                    body: ApproveRequest | None = None):
    db = _db(request)
    settings = _settings(request)
    actor = access.request_actor(request)
    # Windows Hello (lane F): when hello_approvals is on, a click is
    # not enough — the approval runs ONLY with a fresh, single-use
    # Hello token. No token (or a wrong/used/expired one) refuses
    # the approval BEFORE gates.approve runs, so nothing executes.
    if hello.hello_required(db, hello.PREF_HELLO_APPROVALS):
        token = body.hello_token if body else None
        if not hello.verification_store(request.app.state).consume(
                token, "approval"):
            audit.log_event(db, actor=actor, kind="approval",
                            action="approve_denied_hello", target="",
                            detail="hello_required", status="denied")
            return JSONResponse(
                {"ok": False,
                 "error": "Windows Hello check needed — run the Hello "
                          "prompt first, then approve again. Nothing "
                          "was approved."},
                status_code=403)
    approval_row = db.query_one(
        "SELECT conversation_id FROM approvals WHERE id = ?",
        (approval_id,))

    def _approve() -> dict:
        return gates.approve(
            db, settings, approval_id, actor=actor,
            executor=_approval_executor(
                db, settings, actor,
                bot_id=_bot_id_for_conversation(
                    db, approval_row["conversation_id"]
                    if approval_row is not None else None)),
            credential_authorized=bool(
                body.credential_authorized) if body else False,
            dont_ask_again=bool(body.dont_ask_again) if body else False,
            for_task=bool(body.for_task) if body else False)

    # The tool may take a while (a shell command): run it off the event
    # loop so the app stays responsive while the card works.
    result = await asyncio.to_thread(_approve)
    if result.get("ok"):
        run = _resume_after_approval(request.app, approval_id)
        if run is not None:
            result["resume_run_id"] = run.id
            result["resume_run"] = run.public()
            result["resume_note"] = getattr(
                run, "resume_visible_note", run.message)
    return result


def _resume_after_approval(app, approval_id: int,
                           reason: str | None = None):
    """AR-1: a decided chat card wakes the chat — executed AND
    rejected (2026-12-17: reject ke baad reply gum ho jata tha).
    Saves the result as a tool message and starts the agent's next
    turn on its own. Returns the started Run, or None when this
    approval does not resume (a delete's first confirmation, no
    conversation, a browser-agent card). Never raises: a resume
    problem must not undo the approval — but it is NEVER silent:
    the failure lands in the audit log."""
    try:
        db: Database = app.state.db
        row = db.query_one("SELECT * FROM approvals WHERE id = ?",
                           (approval_id,))
        injected = approval_resume.inject(db, app.state.settings, row,
                                          reason=reason)
        if injected is None:
            return None
        cid, note = injected
        registry: RunRegistry = app.state.runs
        bot_id, _err = _resolve_chat_bot(db, cid, None)
        run = registry.create(message=note, conversation_id=cid,
                              skill=None, actor="ora-dot", persist=True,
                              bot_id=bot_id)
        run.resume_actions = [approval_resume.action_entry(row)]
        # Screen ko sirf visible note (saved tool message) — model
        # note ki andar ki instruction chat me kabhi nahi (#133).
        saved = db.query_one(
            "SELECT content FROM messages WHERE conversation_id = ? "
            "AND role = 'tool' ORDER BY id DESC LIMIT 1", (cid,))
        run.resume_visible_note = saved["content"] if saved else note
        offline_resume.note_run_started(app, run)
        registry.start(run, _execute_run(app, run))
        return run
    except Exception as exc:  # noqa: BLE001 — never undo an approval
        # E (2026-12-17): resume fail silent nahi — audit row banta
        # hai (sirf error ki class, koi secret/content nahi). Audit
        # bhi fail ho to bhi approval undo nahi hoga.
        with contextlib.suppress(Exception):
            audit.log_event(
                app.state.db, actor="ora-dot", kind="approval",
                action="resume-failed", target="",
                detail=f"approval {approval_id}: "
                       f"{type(exc).__name__}",
                status="failed")
        return None


class RejectRequest(BaseModel):
    """POST /api/approvals/{id}/reject body. reason is the user's own
    words from "Deny with reason" — optional, stored in the audit
    log (local only) so the refusal is on the record."""
    reason: str | None = None


@approvals_router.post("/api/approvals/{approval_id}/reject")
async def reject_approval_endpoint(approval_id: int, request: Request,
                                   body: RejectRequest | None = None):
    result = gates.reject(
        _db(request), approval_id,
        actor=access.request_actor(request),
        reason=body.reason if body else None,
        settings=_settings(request))
    if result.get("ok"):
        # E (2026-12-17, log #106): reject par bhi resume — model
        # chat me jawab de, chup na rahe. Reason note me jata hai.
        run = _resume_after_approval(
            request.app, approval_id,
            reason=body.reason if body else None)
        if run is not None:
            result["resume_run_id"] = run.id
            result["resume_run"] = run.public()
            result["resume_note"] = getattr(
                run, "resume_visible_note", run.message)
    return result


@approvals_router.post("/api/approvals/{approval_id}/undo")
def undo_approval_endpoint(approval_id: int, request: Request):
    return gates.undo(_db(request), _settings(request), approval_id,
                      actor=access.request_actor(request))


class RewindRequest(BaseModel):
    """POST /api/approvals/rewind body: the gate run id to rewind
    ("browser-agent-3" for a browser run, a chat run id for a chat
    turn)."""
    run_id: str


@approvals_router.post("/api/approvals/rewind")
def rewind_approvals_endpoint(body: RewindRequest, request: Request):
    """Rewind one run (lane K, 4.7): undo every undoable change the
    run executed, newest first. Items that cannot be undone are
    listed in "skipped" with their reason — never silently dropped.
    Undoing a delete is not possible (deletes have no snapshot); a
    rewind never deletes anything itself."""
    return gates.rewind_run(_db(request), _settings(request),
                            body.run_id,
                            actor=access.request_actor(request))


# --- Dot v2: scheduled tasks ----------------------------------------------
# Rule 5: a scheduled task is a standing approval. Creating it IS the
# one-time approval — the UI shows the full definition first. The task
# then runs silently, with zero prompts at run time.

tasks_router = APIRouter()


class TaskCreate(BaseModel):
    name: str
    instruction: str
    schedule_kind: str
    schedule_value: str
    # Phase 2 (triggers): what fires this task. Defaults keep the
    # old shape — a plain time task for the main bot.
    trigger_kind: str = "schedule"
    bot_id: str = "main"
    event_match: dict | None = None


class TaskUpdate(BaseModel):
    name: str | None = None
    instruction: str | None = None
    schedule_kind: str | None = None
    schedule_value: str | None = None
    enabled: bool | None = None
    # Phase 2: a trigger's match and bot can change too.
    event_match: dict | None = None
    bot_id: str | None = None


@tasks_router.get("/api/tasks")
def list_tasks_endpoint(request: Request):
    return {"tasks": scheduler.list_tasks(_db(request))}


@tasks_router.post("/api/tasks")
def create_task_endpoint(body: TaskCreate, request: Request):
    # Phase 2: creating a trigger IS the one-time approval (same as
    # a scheduled task). A webhook trigger's secret comes back here
    # ONCE (webhook_secret) — the list endpoint never shows it.
    return triggers.create_trigger(
        _db(request), name=body.name, instruction=body.instruction,
        trigger_kind=body.trigger_kind,
        schedule_kind=body.schedule_kind,
        schedule_value=body.schedule_value, bot_id=body.bot_id,
        event_match=body.event_match)


@tasks_router.get("/api/tasks/{task_id}")
def get_task_endpoint(task_id: int, request: Request):
    found = scheduler.get_task(_db(request), task_id)
    if found is None:
        return JSONResponse(
            {"error": f"task {task_id} not found"}, status_code=404)
    return {"task": found}


@tasks_router.put("/api/tasks/{task_id}")
def update_task_endpoint(task_id: int, body: TaskUpdate, request: Request):
    return scheduler.update_task(
        _db(request), task_id, name=body.name, instruction=body.instruction,
        schedule_kind=body.schedule_kind,
        schedule_value=body.schedule_value, enabled=body.enabled,
        event_match=body.event_match, bot_id=body.bot_id)


@tasks_router.delete("/api/tasks/{task_id}")
def delete_task_endpoint(task_id: int, request: Request):
    return scheduler.delete_task(_db(request), task_id)


@tasks_router.post("/api/tasks/{task_id}/run")
async def run_task_now_endpoint(task_id: int, request: Request):
    """Run one scheduled task right now (manual trigger from the UI).
    Same standing approval as a scheduled run — zero prompts."""
    db = _db(request)
    task = scheduler.get_task(db, task_id)
    if task is None:
        return JSONResponse(
            {"error": f"task {task_id} not found"}, status_code=404)
    result = await scheduler.run_task(
        db, _settings(request), _adapter(request), task,
        skill_registry=request.app.state.skills,
        actor=access.request_actor(request))
    return {"ok": True, "task": scheduler.get_task(db, task_id),
            "result": result}


class TaskFromText(BaseModel):
    text: str


@tasks_router.post("/api/tasks/from-text")
def create_task_from_text_endpoint(body: TaskFromText, request: Request):
    """One sentence becomes a real trigger (Phase 2): a time
    sentence ("remind me tomorrow at 9", "every weekday at 9,
    summarise my inbox") or an event sentence ("when an email from
    Acme arrives, draft a reply", "when a webhook to acme-order
    arrives, summarise it"). When the words name neither a time
    nor an event, the answer says so plainly, with examples — it
    never invents a trigger. A webhook trigger's secret comes back
    here ONCE (webhook_secret)."""
    parsed = triggers.parse_trigger_text(body.text)
    if parsed is None:
        # A validation failure, not a server error: like
        # create_task's own {"ok": False, "error"} shape, this is a
        # plain 200 so the message (with examples) reaches the user
        # instead of a bare HTTP status.
        return {"ok": False,
                "error": "I could not find a time in that — try one of "
                         "these: " + "; ".join(reminders.REMINDER_EXAMPLES)}
    return triggers.create_trigger(
        _db(request), name=parsed["name"],
        instruction=parsed["instruction"],
        trigger_kind=parsed["trigger_kind"],
        schedule_kind=parsed["schedule_kind"],
        schedule_value=parsed["schedule_value"],
        bot_id=parsed["bot_id"],
        event_match=parsed["event_match"])


class DigestCreate(BaseModel):
    time: str = "08:00"
    days: str = "weekdays"


@tasks_router.post("/api/tasks/digest")
def create_digest_endpoint(body: DigestCreate, request: Request):
    """The morning briefing (v2 item 7.4): one digest task, created
    once. Its run waits as a draft for the user to read. A second
    call returns the existing briefing instead of a duplicate."""
    return scheduler.create_digest_task(
        _db(request), time=body.time, days=body.days)


@tasks_router.post("/api/tasks/{task_id}/undo")
def undo_task_endpoint(task_id: int, request: Request):
    """Undo a trigger's last firing: dismiss its latest pending
    draft (the output waits no longer; anything the run held dies
    with it). It does not unsend anything — nothing was ever sent."""
    return triggers.undo_last_run(_db(request), task_id)


# --- Phase 2: trigger run history -------------------------------------------
# The event log: what fired, when, and how the run ended. The
# drafts list (scheduler_router) is the run OUTPUT; this is the
# run history the Triggers page shows per trigger.

triggers_router = APIRouter()


@triggers_router.get("/api/triggers/events")
def list_trigger_events_endpoint(request: Request,
                                trigger_id: int | None = None):
    return {"events": triggers.list_events(
        _db(request), trigger_id=trigger_id)}


@triggers_router.get("/api/triggers/{trigger_id}/events")
def list_one_trigger_events_endpoint(trigger_id: int, request: Request):
    if scheduler.get_task(_db(request), trigger_id) is None:
        return JSONResponse(
            {"error": f"task {trigger_id} not found"}, status_code=404)
    return {"events": triggers.list_events(
        _db(request), trigger_id=trigger_id)}


# --- Dot v2 scheduler extras: drafts + Windows wake (7.3 / 7.10) ---------
# Drafts are the reviewable output of scheduled runs — the run's
# reply plus anything it wanted to publish and did not. The Windows
# routes register real Scheduled Tasks so due tasks fire with the
# app closed or the PC asleep; on non-Windows they answer honestly
# instead of failing.

scheduler_router = APIRouter()


@scheduler_router.get("/api/drafts")
def list_drafts_endpoint(request: Request, status: str | None = None):
    return {"drafts": scheduler.list_drafts(_db(request), status=status)}


@scheduler_router.get("/api/tasks/{task_id}/drafts")
def list_task_drafts_endpoint(task_id: int, request: Request):
    if scheduler.get_task(_db(request), task_id) is None:
        return JSONResponse(
            {"error": f"task {task_id} not found"}, status_code=404)
    return {"drafts": scheduler.list_drafts(_db(request), task_id=task_id)}


@scheduler_router.post("/api/drafts/{draft_id}/review")
def review_draft_endpoint(draft_id: int, request: Request):
    return scheduler.review_draft(_db(request), draft_id)


@scheduler_router.post("/api/drafts/{draft_id}/dismiss")
def dismiss_draft_endpoint(draft_id: int, request: Request):
    return scheduler.dismiss_draft(_db(request), draft_id)


@scheduler_router.get("/api/scheduler/windows-status")
def windows_status_endpoint(request: Request):
    return windows_scheduler.windows_status(_db(request))


@scheduler_router.post("/api/scheduler/windows-sync")
def windows_sync_endpoint(request: Request):
    """Register the Windows tasks for the enabled Dot tasks (plus the
    15-minute sweeper), and remove Windows tasks whose Dot task is
    gone or disabled. On non-Windows this answers "not supported"
    instead of failing."""
    return windows_scheduler.sync_windows_tasks(_db(request))


@scheduler_router.delete("/api/scheduler/windows-tasks/{task_id}")
def windows_unregister_endpoint(task_id: int, request: Request):
    task = scheduler.get_task(_db(request), task_id)
    if task is None:
        return JSONResponse(
            {"error": f"task {task_id} not found"}, status_code=404)
    return windows_scheduler.unregister_task(
        windows_scheduler.windows_task_name(task_id))


# --- Dot v2: Chrome extension ----------------------------------------------
# The extension's typed entry point. It talks to Dot with the desktop
# token (read from the od_desktop cookie by the extension) and acts
# only on the user's behalf: browser actions go through the same
# approval gate as chat — a click or fill without an approval opens a
# pending approval instead of running.

extension_router = APIRouter()


class ExtensionAction(BaseModel):
    tool: str
    args: dict = {}
    approval_id: int | None = None


@extension_router.get("/api/extension/status")
def extension_status(request: Request):
    settings = _settings(request)
    status = browser.browser_status(settings)
    return {
        "ok": True,
        "connected": True,
        "backend": gui.BACKEND,
        "browser_running": status.get("running", False),
        "browser_url": status.get("url"),
        "pending_approvals": len(gates.pending_approvals(_db(request))),
    }


@extension_router.post("/api/extension/action")
def extension_action_endpoint(body: ExtensionAction, request: Request):
    db = _db(request)
    settings = _settings(request)
    actor = access.request_actor(request)
    if body.tool not in tools._HANDLERS:
        return JSONResponse(
            {"ok": False, "error": f"unknown tool: {body.tool}"},
            status_code=400)
    if body.tool not in ("browser_open", "browser_read", "browser_click",
                         "browser_fill", "browser_download", "browser_close",
                         "gui_move", "gui_click", "gui_double_click",
                         "gui_scroll", "gui_type", "gui_key"):
        return JSONResponse(
            {"ok": False,
             "error": f"tool {body.tool} is not available to the extension"},
            status_code=400)
    gate = gates.Gate.extension()
    return tools.run_tool(db, settings, body.tool, body.args,
                          actor=actor, gate=gate)


# --- Browser agent ---------------------------------------------------------
# A multi-step web task in the real browser, one gated action at a
# time. Start returns the run at once (202); the run is driven in the
# background and polled. A sensitive step pauses the run with a pending
# approval — approve it (existing /api/approvals endpoint), then resume
# here. A secret the user types at approval time is held in memory
# only, for this run, and never stored.

browser_agent_router = APIRouter()


class BrowserAgentRunRequest(BaseModel):
    task: str
    kind: str | None = None  # 'chromium' (default) or 'chrome'
    headless: bool | None = None
    # Chat-started runs link back to their chat thread so the inline
    # chat card and the run stay tied together.
    conversation_id: str | None = None
    bot_id: str | None = None  # Phase 5: whose browser it drives


class BrowserAgentSecretRequest(BaseModel):
    name: str
    value: str
    # T11 Secrets: when the card also saves the credential into
    # Secrets, the user ticks "Save in Secrets" and gives the account
    # id for it. Both must be present — a save with no account id is
    # refused by the vault, and the run-only secret still stands.
    save_to_secrets: bool = False
    account_id: str | None = None


class BrowserAgentResumeRequest(BaseModel):
    note: str | None = None


async def _execute_agent_run(app, run_id: int, first_message: str,
                             chat_run, bot_id: str | None = None) -> None:
    """Worker task for one browser-agent run. Drives the turns under
    the one-active-run slot, so it never fights a chat run for the GPU.
    The terminal state is set by browser_agent.drive_run itself. A
    Stop cancels this task (the registry attached it to chat_run)."""
    registry: RunRegistry = app.state.runs
    db: Database = app.state.db
    settings: Settings = app.state.settings
    adapter: OllamaAdapter = app.state.adapter
    try:
        async with registry.slot(settings.model):
            # F5: browser-agent run bhi slot milne par hi "running"
            # hai; usse pehle sach "queued" hai.
            chat_run.status = "running"
            drive_kwargs = {"chat_run": chat_run}
            if bot_id is not None:
                drive_kwargs["bot_id"] = bot_id
            await browser_agent.drive_run(
                db, settings, adapter, run_id, first_message,
                **drive_kwargs)
    except asyncio.CancelledError:
        browser_agent.stop_run(db, run_id)
        raise
    except Exception as e:  # noqa: BLE001 — a run must never die silently
        browser_agent.stop_run(db, run_id)
        audit.log_event(db, actor="browser-agent", kind="browser-agent",
                        action="failed", target=f"run {run_id}",
                        detail=f"run failed: {e}", status="failed")


def _start_browser_agent_run(request: Request, task: str,
                             kind: str | None = None,
                             headless: bool | None = None,
                             conversation_id: str | None = None,
                             bot_id: str | None = None):
    """Create + start a browser-agent run in one call. Shared by the
    Browser Agent page route, the chat route, and retry — the chat
    card never needs a separate Start press elsewhere. The returned
    run object carries start_url/current_url/turn/progress/error/
    retryable for inline polling."""
    db = _db(request)
    settings = _settings(request)
    bot, error = _browser_bot_or_404(request, bot_id)
    if error is not None:
        return error
    busy = living.live_browser_task(db)
    if busy is not None:
        return JSONResponse(
            {"error": f"A browser task is already running (#{busy['id']}). "
                      "Stop it first, or wait for it to finish."},
            status_code=409)
    driver = settings.browser_driver
    if driver == "browser-use":
        browser.configure_browser_use_driver(
            settings,
            allowed_domains=browser_agent.extract_domains(task, settings),
            secrets={},
            kind=kind or "chromium",
            headless=True if headless is None else headless,
            bot_id=bot)
    row = browser_agent.create_run(
        db, task, driver=driver, conversation_id=conversation_id)
    registry: RunRegistry = request.app.state.runs
    chat_run = registry.create(
        message=task, conversation_id=conversation_id,
        skill="browser-agent", actor="browser-agent")
    registry.start(chat_run, _execute_agent_run(
        request.app, row["id"], task, chat_run, bot_id=bot))
    return row


@browser_agent_router.post("/api/browser-agent/run", status_code=202)
async def start_browser_agent_run(body: BrowserAgentRunRequest,
                                  request: Request):
    """Start a browser-agent run. Returns the run at once — poll
    GET /api/browser-agent/runs/{id} for steps and the Done card."""
    task = (body.task or "").strip()
    if not task:
        return JSONResponse({"error": "task is empty"}, status_code=400)
    return _start_browser_agent_run(
        request, task, kind=body.kind, headless=body.headless,
        conversation_id=body.conversation_id, bot_id=body.bot_id)


@browser_agent_router.post("/api/browser-agent/from-chat", status_code=202)
async def start_browser_agent_run_from_chat(body: BrowserAgentRunRequest,
                                            request: Request):
    """Start-from-chat: create + start a run in ONE call from the chat
    window (no Browser Agent page, no second Start). Returns the run
    object at once; the inline chat card polls
    GET /api/browser-agent/runs/{id} for turn/current_url/progress/
    error/retryable and uses the existing stop/take-control/resume/
    secret routes. Approval gates are unchanged: a sensitive step
    still pauses the run as awaiting_approval with pending_approval
    on the polled run object."""
    task = (body.task or "").strip()
    if not task:
        return JSONResponse({"error": "task is empty"}, status_code=400)
    return _start_browser_agent_run(
        request, task, kind=body.kind, headless=body.headless,
        conversation_id=body.conversation_id, bot_id=body.bot_id)


@browser_agent_router.post("/api/browser-agent/runs/{run_id}/retry",
                           status_code=202)
async def retry_browser_agent_run(run_id: int, request: Request):
    """Retry a failed/stopped/needs-user run: a NEW run with the same
    task, created + started in one call (the chat card's Retry)."""
    db = _db(request)
    row = browser_agent.get_run(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    if not row.get("retryable"):
        return JSONResponse(
            {"error": f"run {run_id} is {row['status']} — only a "
                      "failed, stopped, or needs-user run can be retried"},
            status_code=400)
    return _start_browser_agent_run(
        request, row["task"],
        conversation_id=row.get("conversation_id"))


@browser_agent_router.get("/api/browser-agent/active")
def active_browser_agent_runs(request: Request):
    """Unfinished runs, for the nav Browser badge (polled by the UI).
    Same auth as every /api route; no task text."""
    runs = browser_agent.active_runs(_db(request))
    return {"count": len(runs), "runs": runs}


@browser_agent_router.get("/api/browser-agent/runs")
def list_browser_agent_runs(request: Request):
    return {"runs": browser_agent.list_runs(_db(request))}


@browser_agent_router.get("/api/browser-agent/runs/{run_id}")
def get_browser_agent_run(run_id: int, request: Request):
    db = _db(request)
    row = browser_agent.get_run(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    if row["pending_approval_id"]:
        row["pending_approval"] = gates.get_approval(
            db, row["pending_approval_id"])
    return row


@browser_agent_router.post("/api/browser-agent/runs/{run_id}/secret")
async def set_browser_agent_secret(run_id: int,
                                   body: BrowserAgentSecretRequest,
                                   request: Request):
    """Hold a secret for this run only, in memory. The value is never
    stored in the database or the audit log. Used when the user types a
    password at approval time: send it here, then approve the card,
    then resume the run.

    T11 Secrets (card-save hook): when the request also carries
    save_to_secrets + an account_id, the same value is ALSO saved
    into Secrets (vault.save_card_credential), keyed by the host of
    the page the run last opened + that account id — so the next
    login to the same account reads it from Secrets instead of
    asking again. The run-only secret is set FIRST, so a vault
    refusal never breaks the run; the response reports
    saved_to_secrets, and the vault audit event carries platform +
    id only, never the value."""
    db = _db(request)
    row = browser_agent.get_run(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    if row["status"] != "awaiting_approval":
        return JSONResponse(
            {"error": f"run {run_id} is {row['status']} — a secret can "
                      "only be given while it awaits approval"},
            status_code=400)
    name = (body.name or "").strip()
    if not name or not re.match(r"^[A-Za-z0-9_-]{1,64}$", name):
        return JSONResponse({"error": "bad secret name"}, status_code=400)
    if not body.value:
        return JSONResponse({"error": "secret value is empty"},
                            status_code=400)
    browser_agent.set_run_secret(run_id, name, body.value)
    if _settings(request).browser_driver == "browser-use":
        driver = browser.get_browser_use_driver(_settings(request))
        driver.set_secrets(browser_agent.run_secrets(run_id))
    audit.log_event(db, actor="user", kind="browser-agent",
                    action="secret", target=f"run {run_id}",
                    detail=f"secret '{name}' given for this run only",
                    status="ok")
    saved_to_secrets = False
    if body.save_to_secrets and (body.account_id or "").strip():
        site = _browser_run_site(row)
        if site is not None:
            saved = vault.save_card_credential(
                db, _settings(request).data_dir, site,
                body.account_id.strip(), body.value)
            if saved.get("ok"):
                saved_to_secrets = True
                account = saved["account"]
                audit.log_event(
                    db, actor="user", kind="vault", action="card-save",
                    target=f"{account['site']} {account['account_id']}",
                    detail="", status="ok")
    return {"ok": True, "run_id": run_id, "name": name,
            "saved_to_secrets": saved_to_secrets}


def _browser_run_site(run: dict) -> str | None:
    """The host of the page a browser-agent run last opened — the
    platform a card-saved credential is keyed by (T11). The run's
    steps are sanitised (a credential fill keeps the selector only),
    so no secret can leak through here. None when the run never
    opened a page."""
    for step in reversed(run.get("steps") or []):
        if (step or {}).get("tool") != "browser_open":
            continue
        url = ((step.get("args") or {}).get("url") or "").strip()
        if not url:
            continue
        try:
            host = urlparse(url).hostname or ""
        except ValueError:
            return None
        host = host.lower().removeprefix("www.")
        return host or None
    return None


@browser_agent_router.post("/api/browser-agent/runs/{run_id}/resume",
                           status_code=202)
async def resume_browser_agent_run(run_id: int,
                                   body: BrowserAgentResumeRequest,
                                   request: Request):
    """Resume a run that awaits approval. The pending approval must
    already be decided: approved -> the run continues from that step
    (the model re-calls the approved tool and gets its result);
    rejected -> the run stops cleanly with a plain message."""
    db = _db(request)
    row = browser_agent.get_run(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    if row["status"] != "awaiting_approval":
        return JSONResponse(
            {"error": f"run {run_id} is {row['status']} — only a run "
                      "awaiting approval can be resumed"},
            status_code=400)
    approval = gates.get_approval(db, row["pending_approval_id"] or -1)
    if approval is None:
        return JSONResponse({"error": "pending approval not found"},
                            status_code=400)
    if approval["status"] == "pending" or approval["status"] == "awaiting_second":
        return JSONResponse(
            {"error": "approve or reject the pending step first"},
            status_code=400)
    if approval["status"] == "rejected":
        browser_agent.stop_run(db, run_id)
        audit.log_event(db, actor="user", kind="browser-agent",
                        action="stopped", target=f"run {run_id}",
                        detail=f"user rejected: {approval['what'][:200]}",
                        status="ok")
        return browser_agent.get_run(db, run_id)
    note = (body.note or "").strip()
    if not note:
        args = approval.get("args") or {}
        note = (f"The user approved: {approval['what']}. Call "
                f"{approval['tool']} again with exactly these arguments: "
                f"{args} — the result is ready. Then continue the task.")
    registry: RunRegistry = request.app.state.runs
    chat_run = registry.create(
        message=note, conversation_id=row["conversation_id"],
        skill="browser-agent", actor="browser-agent")
    registry.start(chat_run, _execute_agent_run(
        request.app, run_id, note, chat_run))
    return browser_agent.get_run(db, run_id)


@browser_agent_router.post("/api/browser-agent/runs/{run_id}/stop")
async def stop_browser_agent_run(run_id: int, request: Request):
    """Stop a run. Idempotent: stopping a finished run reports its
    real state, never an error."""
    db = _db(request)
    registry: RunRegistry = request.app.state.runs
    chat_run_id = browser_agent._LIVE_CHAT_RUN.get(run_id)
    if chat_run_id:
        registry.request_stop(chat_run_id)
    row = browser_agent.stop_run(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    return {"ok": True, "run": row}


@browser_agent_router.post("/api/browser-agent/runs/{run_id}/take-control")
async def take_control_browser_agent_run(run_id: int, request: Request):
    """Take control (lane K, 5.3): the user takes over the browser
    mid-task. The run stops and Dot will not touch the page again,
    but the browser stays OPEN for the user to click and type in.
    Idempotent like stop: taking control of a finished run reports
    its real state."""
    db = _db(request)
    registry: RunRegistry = request.app.state.runs
    chat_run_id = browser_agent._LIVE_CHAT_RUN.get(run_id)
    if chat_run_id:
        registry.request_stop(chat_run_id)
    row = browser_agent.take_control(db, run_id)
    if row is None:
        return JSONResponse(
            {"error": f"browser-agent run {run_id} not found"},
            status_code=404)
    return {"ok": True, "run": row}


# --- Phase 2: Media Studio -------------------------------------------
# Local creative jobs (banner / image / video / audio), ported from
# draft PR #16 (branch dot-phase2-2026-11-25). Every job runs only
# because the user asked for it (v2 rule 1) and is audited.
# Mutating endpoints are local-only, like owner setup: the desktop on
# this machine may run them; a paired phone gets 403. (Port note: PR
# #16 used access.is_local_host, which main HEAD does not have — the
# main-HEAD idiom is access.is_desktop, same meaning here: desktop
# token, or the test client.)

media_router = APIRouter()


def _local_only(request: Request, what: str):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False, "error": f"{what} is only possible on this computer"},
            status_code=403,
        )
    return None


def _media_audit(db, action: str, target: str, result: dict) -> None:
    audit.log_event(db, actor="user", kind="media", action=action,
                    target=target,
                    detail=str(result)[:1000],
                    status="ok" if result.get("ok") else "failed")


class BannerRequest(BaseModel):
    title: str
    preset: str = "youtube"
    subtitle: str = ""


class ImageResizeRequest(BaseModel):
    path: str
    width: int
    height: int


class VideoTrimRequest(BaseModel):
    path: str
    start_seconds: float = 0
    duration_seconds: float = 0


class VideoPathRequest(BaseModel):
    path: str


class AudioTrimRequest(BaseModel):
    path: str
    start_seconds: float = 0
    duration_seconds: float = 0
    fade_out_seconds: float = 0


class UseInChatRequest(BaseModel):
    conversation_id: str
    name: str


@media_router.get("/api/media/files")
def media_files(request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    return {"ok": True, "files": media.list_files(_settings(request))}


@media_router.post("/api/media/use-in-chat")
def media_use_in_chat(body: UseInChatRequest, request: Request):
    """Put one Media Studio output into a chat as a user message, so
    Dot can work with it. By plain file name only."""
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    db = _db(request)
    settings = _settings(request)
    path = media.pick_file(settings, body.name)
    if path is None:
        result = {"ok": False, "error": "that media file was not found"}
    elif db.query_one("SELECT id FROM conversations WHERE id = ?",
                      (body.conversation_id,)) is None:
        result = {"ok": False, "error": "conversation not found"}
    else:
        now = audit.now_iso()
        text = (f"Use this {media._kind_of(path)} file: {path.name}\n"
                f"Path: {path}")
        cur = db.execute(
            "INSERT INTO messages (conversation_id, role, content, "
            "created_at) VALUES (?, 'user', ?, ?)",
            (body.conversation_id, text, now))
        db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
                   (now, body.conversation_id))
        result = {"ok": True, "message_id": cur.lastrowid, "content": text,
                  "name": path.name}
    _media_audit(db, "use_in_chat", str(body.name)[:200], result)
    return result


@media_router.post("/api/media/banner")
def media_banner(body: BannerRequest, request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    result = media.create_banner(
        _settings(request), body.title, preset=body.preset,
        subtitle=body.subtitle)
    _media_audit(_db(request), "banner", body.title, result)
    return result


@media_router.post("/api/media/image/resize")
def media_image_resize(body: ImageResizeRequest, request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    result = media.resize_image(
        _settings(request), body.path, body.width, body.height)
    _media_audit(_db(request), "image_resize", body.path, result)
    return result


@media_router.post("/api/media/video/trim")
def media_video_trim(body: VideoTrimRequest, request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    result = media.trim_video(
        _settings(request), body.path,
        body.start_seconds, body.duration_seconds)
    _media_audit(_db(request), "video_trim", body.path, result)
    return result


@media_router.post("/api/media/video/vertical")
def media_video_vertical(body: VideoPathRequest, request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    result = media.vertical_video(_settings(request), body.path)
    _media_audit(_db(request), "video_vertical", body.path, result)
    return result


@media_router.post("/api/media/audio/trim")
def media_audio_trim(body: AudioTrimRequest, request: Request):
    denied = _local_only(request, "Media Studio")
    if denied is not None:
        return denied
    result = media.trim_audio(
        _settings(request), body.path,
        body.start_seconds, body.duration_seconds,
        fade_out_seconds=body.fade_out_seconds)
    _media_audit(_db(request), "audio_trim", body.path, result)
    return result


# --- Phase 2: Skills / Plugins loader --------------------------------
# Install / enable / disable / uninstall live behind the SkillSpector
# scan gate (plugin_loader). A blocked scan is refused visibly: the
# API returns blocked=true with the findings, the refusal is recorded
# in the registry, and an audit event with status "blocked" is written.
# Installs and deletes are local-only; uninstall needs the v2
# double-confirm (confirm + confirm_again).

plugins_router = APIRouter()


class PluginInstallRequest(BaseModel):
    path: str
    approved: bool = False


class PluginUninstallRequest(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


@plugins_router.get("/api/plugins")
def list_plugins_endpoint(request: Request):
    return plugin_loader.list_plugins(_settings(request))


@plugins_router.get("/api/plugins/builtin")
def list_builtin_plugins_endpoint(request: Request):
    """Skills that ship with Dot, ready to install with one click.

    Lane C addition (not in PR #16): the Skills pane needs the
    server-side path of the built-in pack — the browser cannot know
    it. Only the name, path and description leave the machine, and
    only to the desktop (local-only, like install).
    """
    denied = _local_only(request, "Plugin install")
    if denied is not None:
        return denied
    from pathlib import Path

    builtin = (Path(__file__).resolve().parent.parent
               / "plugins_builtin" / "cinematic")
    return {"builtin": [{
        "name": "cinematic",
        "path": str(builtin),
        "description": "Built-in Cinematic Skill — banners, photo "
                       "resize, video trim, Reels 9:16 crop, audio "
                       "trim. Ships with Dot; installs behind the "
                       "SkillSpector scan gate like any other skill.",
    }]}


@plugins_router.post("/api/plugins/install")
def install_plugin_endpoint(body: PluginInstallRequest, request: Request):
    denied = _local_only(request, "Plugin install")
    if denied is not None:
        return denied
    db = _db(request)
    result = plugin_loader.install_plugin(
        _settings(request), body.path, approved=body.approved)
    audit.log_event(
        db, actor="user", kind="plugin",
        action="install_blocked" if result.get("blocked") else "install",
        target=body.path,
        detail=str(result.get("reason") or result.get("error") or "")[:1000],
        status="blocked" if result.get("blocked")
               else ("ok" if result.get("ok") else "failed"),
    )
    return result


@plugins_router.post("/api/plugins/{name}/enable")
def enable_plugin_endpoint(name: str, request: Request):
    denied = _local_only(request, "Plugin changes")
    if denied is not None:
        return denied
    result = plugin_loader.set_plugin_enabled(_settings(request), name, True)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="plugin",
                        action="enable", target=name, detail="", status="ok")
    return result


@plugins_router.post("/api/plugins/{name}/disable")
def disable_plugin_endpoint(name: str, request: Request):
    denied = _local_only(request, "Plugin changes")
    if denied is not None:
        return denied
    result = plugin_loader.set_plugin_enabled(_settings(request), name, False)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="plugin",
                        action="disable", target=name, detail="", status="ok")
    return result


@plugins_router.delete("/api/plugins/{name}")
def uninstall_plugin_endpoint(name: str, body: PluginUninstallRequest,
                              request: Request):
    denied = _local_only(request, "Plugin uninstall")
    if denied is not None:
        return denied
    result = plugin_loader.uninstall_plugin(
        _settings(request), name,
        confirm=body.confirm, confirm_again=body.confirm_again)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="plugin",
                        action="uninstall", target=name, detail="",
                        status="ok")
    return result


# --- Voice pane -------------------------------------------------------------
# Read-aloud FIRST, push-to-talk SECOND, live conversation LAST (Nov 23
# recommendation). What is real today:
# - Read-aloud + push-to-talk run on the BROWSER's own speech services
#   (speechSynthesis / SpeechRecognition) AND, when the PC has them
#   installed, on LOCAL engines: /api/voice/speak (Piper TTS) and
#   /api/voice/transcribe (faster-whisper STT). The pane shows which
#   is real on this PC via /api/voice/engines — local voice is never
#   claimed when no engine is installed.
# - Live conversation is NOT wired: the pane's control stays disabled
#   with "Coming Soon". The barge-in engine (voice.py, draft PR #15)
#   IS real — this router reports its measured decision latency on
#   synthetic audio — but no live mic path exists, and the status says
#   so plainly.
# The three settings (ASR language / reply language / voice) are
# separate fields, stored locally, validated independently.
# Every route is token-gated by the middleware like all /api/ routes.

voice_router = APIRouter()


class VoiceSettingsUpdate(BaseModel):
    asr_language: str | None = None
    reply_language: str | None = None
    voice: str | None = None


@voice_router.get("/api/voice/settings")
def get_voice_settings_endpoint(request: Request):
    return {"settings": voice_settings.get_voice_settings(_db(request))}


@voice_router.put("/api/voice/settings")
def update_voice_settings_endpoint(body: VoiceSettingsUpdate,
                                   request: Request):
    db = _db(request)
    result = voice_settings.update_voice_settings(
        db, asr_language=body.asr_language,
        reply_language=body.reply_language, voice=body.voice)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor=access.request_actor(request), kind="voice",
                    action="settings", target=",".join(result["changed"]),
                    detail=",".join(
                        f"{k}={result['settings'][k]}"
                        for k in result["changed"]),
                    status="ok")
    return result


@voice_router.get("/api/voice/barge-in")
def get_voice_barge_in(request: Request):
    """The real barge-in engine's status — measured, not claimed.

    ``latency`` is the onset -> stop-issued decision latency measured
    on synthetic PCM (see voice.measure_barge_in_latency): decision
    audio + stop-callback wall time. Physical silence on a live mic
    is NOT measured here and is NOT claimed — that needs the live-mic
    demo with Teji at the mic, which is still owed.
    ``live_mic`` / ``live_conversation`` are True only while a live
    voice session is actually open (lane I) — with no session they
    stay False, as before.
    """
    controller = BargeInController()
    latency = measure_barge_in_latency(reps=10)
    gate = controller.gate
    live = len(_live_hub(request).active()) > 0
    return {
        "available": True,
        "engine": "two-stage energy-gated barge-in (voice.py, draft PR #15)",
        "state": controller.state,
        "live_mic": live,
        "live_conversation": live,
        "gate": {
            "margin_db": gate.margin_db,
            "consecutive_frames": gate.consecutive,
            "echo_gain": gate.echo_gain,
            "min_mic_rms": gate.min_mic_rms,
        },
        "latency": latency.as_dict(),
        "note": ("Engine measured on synthetic audio only. Live "
                 "conversation needs a working ASR + TTS engine on the "
                 "PC and a live-mic test — not wired yet."
                 if not live else
                 "A live voice session is open: mic frames are being "
                 "gated by this engine right now."),
    }


@voice_router.get("/api/voice/last-reply")
def get_voice_last_reply(request: Request):
    """Dot's latest assistant reply, for the pane's Read aloud button.
    Null when Dot has never replied yet — the pane disables the
    button and says so instead of speaking nothing."""
    row = _db(request).query_one(
        "SELECT conversation_id, content FROM messages "
        "WHERE role = 'assistant' ORDER BY id DESC LIMIT 1")
    if row is None:
        return {"reply": None, "conversation_id": None}
    return {"reply": row["content"], "conversation_id": row["conversation_id"]}


# --- Live conversation (lane I — Dot v2 2.3, 2.4, 2.8, 2.10) -----------
# The full-duplex loop: mic PCM in over a WebSocket, STT -> the same
# agent turn as text chat -> TTS audio out, with the two-stage
# barge-in gate live while Dot speaks. The engines are lane E's
# local ones (live_voice.register_engines); until they exist the
# status says so plainly and start is refused — audio is never sent
# to a cloud service instead. Sessions live in memory only; the chat
# history is the durable record.

def _live_hub_from_app(app) -> LiveVoiceHub:
    hub = getattr(app.state, "live_voice_hub", None)
    if hub is None:
        hub = LiveVoiceHub()
        app.state.live_voice_hub = hub
    return hub


def _live_hub(request: Request) -> LiveVoiceHub:
    return _live_hub_from_app(request.app)


def _ws_authorized(websocket: WebSocket, settings, data_dir) -> bool:
    """The desktop token check for the live-voice WebSocket.

    BaseHTTPMiddleware never sees websocket handshakes, so the check
    runs here, with the same rules as the HTTP routes: loopback (or
    the public URL) host, plus the desktop token from the header, the
    Bearer token, the desktop cookie the browser sends on a
    same-origin handshake — or, for non-browser clients, the ?token=
    query parameter. The token value is never logged. The test client
    (host "testserver") counts as the desktop, like the HTTP routes.
    """
    if not access._host_allowed(websocket, settings):
        return False
    if access.is_test_client(websocket):
        # The test client counts as the desktop, like the HTTP
        # routes (see access.py) — peer-checked, so a remote caller
        # forging Host: testserver gets nothing (Phase 0).
        return True
    # Phase 0: a browser handshake carries an Origin; it must be an
    # allowed one, so another site cannot open this socket with the
    # desktop cookie riding along. Non-browser clients send no
    # Origin and prove themselves with the token below.
    origin = websocket.headers.get("origin")
    if origin and not access._origin_allowed(websocket, settings):
        return False
    token = access.desktop_token_of(websocket)
    if not token:
        token = websocket.query_params.get("token")
    if not token:
        return False
    expected = access.get_or_create_desktop_token(data_dir)
    return access.verify_desktop_token(token, expected)


@voice_router.get("/api/voice/latency")
def get_voice_latency(request: Request):
    """Published voice latency (v2 2.8): the real numbers.

    ``barge_in`` — onset -> stop-issued decision latency, measured
    on synthetic PCM at request time (same as /api/voice/barge-in).
    ``turns`` — utterance-end -> first-audio p50/p95 from the stored
    turns (voice_latency_turns), with the engine that produced them.
    ``spike_reference`` — the Nov 23 PC spike numbers, labelled as
    the old path's baseline, never this build's numbers. When no
    turn has ever been measured, p95 is null and the response says
    so instead of inventing one.
    """
    db = _db(request)
    latency = measure_barge_in_latency(reps=10)
    turns = live_voice.load_turn_stats(db)
    return {
        "barge_in": latency.as_dict(),
        "turns": turns,
        "first_useful_audio_target_ms": live_voice.FIRST_AUDIO_TARGET_MS,
        "spike_reference": live_voice.SPIKE_REFERENCE,
        "measured_with": turns.get("engine") or "no turns measured yet",
        "note": ("No voice turn has been measured on this PC yet — "
                 "p95 is null, never filled in from another machine's "
                 "numbers.") if turns["count"] == 0 else
                "p95 is from the stored turns on this PC.",
    }


@voice_router.get("/api/voice/live/status")
def get_live_voice_status(request: Request):
    """Can Dot hold a live spoken conversation right now? The honest
    answer: only when a local STT + TTS engine is installed. The
    pane enables Start from this, and shows the reason when not."""
    stt, tts = get_engines()
    available = live_voice.engines_available()
    return {
        "engine_available": available,
        "stt": stt.engine_name,
        "tts": tts.engine_name,
        "sessions": _live_hub(request).active(),
        "sample_rate": live_voice.SAMPLE_RATE,
        "note": ("Live conversation is ready — local engines "
                 "installed, audio stays on this PC."
                 if available else
                 "No local speech engine is installed yet — live "
                 "conversation needs whisper.cpp STT + Piper TTS "
                 "(lane E). Read-aloud and push-to-talk still work "
                 "in the Voice pane."),
    }


@voice_router.websocket("/api/voice/live")
async def live_voice_socket(websocket: WebSocket):
    """The live audio socket. One conversation per connection.

    The browser sends mic PCM16 mono 16 kHz as binary frames (or
    {"type": "mic", "data_b64": ...} text frames) and receives JSON
    events: hello / state / transcript / reply_text / audio
    (base64 PCM) / stopped (barge-in) / confirm_result / resumed /
    turn_latency / error. Send {"type": "stop"} to end cleanly.
    A live turn runs the same agent loop as text chat, under the
    one-active-run slot, with the voice addendum — so approvals,
    Stop, and the audit trail behave exactly as in text chat.
    """
    app = websocket.app
    settings = app.state.settings
    db: Database = app.state.db
    data_dir = db.path.parent if getattr(db, "path", None) is not None \
        else settings.data_dir
    if not _ws_authorized(websocket, settings, data_dir):
        await websocket.close(code=1008)
        audit.log_event(db, actor="auth", kind="auth", action="denied",
                        target="/api/voice/live",
                        detail="live voice socket without a valid token",
                        status="denied")
        return
    await websocket.accept()
    stt, tts = get_engines()
    registry: RunRegistry = app.state.runs
    voice_cfg = voice_settings.get_voice_settings(db)
    hub = _live_hub_from_app(app)

    # The barge-in stop: cancel the in-flight agent run for this
    # session, if one is running. The registry owns the task, so a
    # stop here is the same real Stop as the chat Stop button.
    session_holder: dict[str, LiveVoiceSession | None] = {"s": None}

    def _stop_run() -> None:
        session = session_holder["s"]
        if session is not None and session.active_run_id:
            registry.request_stop(session.active_run_id)

    session = LiveVoiceSession(
        stt, tts, settings=voice_cfg,
        # Composer live voice (spec 15): the open chat conversation,
        # so spoken turns are saved to the same thread the user sees.
        conversation_id=(
            websocket.query_params.get("conversation_id") or None),
        on_stop_run=_stop_run)
    session_holder["s"] = session
    session.attach_db(db)
    hub.create(session)
    session.start()
    audit.log_event(db, actor="desktop", kind="voice", action="live_start",
                    target=session.id,
                    detail=f"stt={stt.engine_name} tts={tts.engine_name}",
                    status="ok" if live_voice.engines_available()
                    else "failed")
    if not live_voice.engines_available():
        await websocket.send_json({
            "type": "hello",
            "session_id": session.id,
            "state": session.state,
            "engine_available": False,
            "error": "No local speech engine is installed yet — live "
                     "conversation needs whisper.cpp STT + Piper TTS "
                     "(lane E). Read-aloud and push-to-talk still work.",
        })
        await websocket.close(code=1000)
        hub.remove(session.id)
        return
    await websocket.send_json({
        "type": "hello",
        "session_id": session.id,
        "state": session.state,
        "conversation_id": session.conversation_id,
        "engine_available": True,
        "stt": stt.engine_name,
        "tts": tts.engine_name,
    })

    async def _run_chat_fn(transcript, conversation_id, addendum):
        run = registry.create(
            message=transcript, conversation_id=conversation_id,
            skill=None, actor="desktop")
        session.active_run_id = run.id
        registry.start(
            run, _execute_run(app, run, system_addendum=addendum))
        try:
            await run.task
        except asyncio.CancelledError:
            return {"reply": None, "status": "cancelled",
                    "conversation_id": run.conversation_id}
        result = run.result or {}
        return {"reply": result.get("reply"), "status": run.status,
                "conversation_id": run.conversation_id}

    async def _transcribe(audio: bytes, purpose: str) -> str | None:
        """STT in a worker thread (it blocks on the engine). None
        means it failed — the caller reports it honestly."""
        t0 = time.monotonic()
        try:
            text = await asyncio.to_thread(
                stt.transcribe, audio, 16000,
                voice_cfg.get("asr_language", "en-IN"))
        except EngineUnavailable as e:
            session.failures += 1
            await session.events.put({
                "type": "error", "code": "stt_unavailable",
                "detail": str(e), "state": session.state})
            return None
        except Exception as e:  # noqa: BLE001 — STT must never kill
            session.failures += 1  # the socket; report and listen on.
            await session.events.put({
                "type": "error", "code": "stt_failed",
                "detail": f"Could not understand that ({e}) — try again.",
                "state": session.state})
            return None
        if purpose == "turn":
            session._last_stt_ms = (time.monotonic() - t0) * 1000.0
        return (text or "").strip()

    async def _turn_from_audio(audio: bytes, utterance_end_ms: float):
        text = await _transcribe(audio, "turn")
        if not text:
            if text == "":
                await session.events.put({
                    "type": "error", "code": "stt_empty",
                    "detail": "Heard something but got no words — "
                              "try again.",
                    "state": session.state})
            return
        if not session.start_turn(text, _run_chat_fn, utterance_end_ms):
            await session.events.put({
                "type": "error", "code": "turn_busy",
                "detail": "Dot is still answering — try again in a "
                          "moment.",
                "state": session.state})

    async def _confirm_from_audio(audio: bytes):
        """Stage 2 after a barge-in: transcribe what the user said
        while Dot was silent, then confirm or resume."""
        t0 = time.monotonic()
        text = await _transcribe(audio, "confirm")
        if text is None:
            # STT failed: resume Dot rather than hang in confirming.
            result = session.confirm(detector=NullDetector())
        else:
            result = session.confirm(transcript=text)
        await session.events.put({
            "type": "confirm_result",
            "confirmed": bool(result.get("confirmed")),
            "state": session.state,
            "transcript": text,
        })
        if result.get("confirmed") and text:
            # The confirmed interrupt IS the next turn: run it on
            # the transcript, not by re-transcribing. Its STT time
            # is the confirm transcription just done.
            session._last_stt_ms = (time.monotonic() - t0) * 1000.0
            if not session.start_turn(text, _run_chat_fn,
                                      time.monotonic() * 1000.0):
                await session.events.put({
                    "type": "error", "code": "turn_busy",
                    "detail": "Dot is still answering — try again in "
                              "a moment.",
                    "state": session.state})
        elif not result.get("confirmed"):
            await session.events.put({"type": "resumed",
                                      "state": session.state})
            session.start_replay()

    async def _sender():
        while True:
            event = await session.events.get()
            await websocket.send_json(event)

    sender = asyncio.create_task(_sender())
    pending: set[asyncio.Task] = set()
    confirm_deadline: asyncio.Task | None = None

    async def _confirm_fallback():
        """If the user says nothing (or keeps talking) after a
        barge-in, confirm with whatever was buffered after 3.5 s —
        the session must never hang in confirming."""
        await asyncio.sleep(3.5)
        if session.state == "confirming":
            await _confirm_from_audio(session.confirm_audio())

    async def _on_frame(frame: bytes):
        nonlocal confirm_deadline
        for event in session.feed_mic(frame):
            if event["type"] == "utterance":
                task = asyncio.create_task(_turn_from_audio(
                    event["audio"], time.monotonic() * 1000.0))
                pending.add(task)
                task.add_done_callback(pending.discard)
            elif event["type"] == "stopped":
                await session.events.put(event)
                if confirm_deadline is None or confirm_deadline.done():
                    confirm_deadline = asyncio.create_task(
                        _confirm_fallback())
            elif event["type"] == "confirm_ready":
                if confirm_deadline is not None:
                    confirm_deadline.cancel()
                task = asyncio.create_task(
                    _confirm_from_audio(event["audio"]))
                pending.add(task)
                task.add_done_callback(pending.discard)
            else:
                await session.events.put(event)

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                await _on_frame(message["bytes"])
                continue
            text = message.get("text") or ""
            if not text:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            mtype = data.get("type")
            if mtype == "mic" and data.get("data_b64"):
                try:
                    await _on_frame(base64.b64decode(data["data_b64"]))
                except ValueError:
                    continue
            elif mtype == "stop":
                break
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        if confirm_deadline is not None:
            confirm_deadline.cancel()
        for task in pending:
            task.cancel()
        hub.remove(session.id)
        audit.log_event(db, actor="desktop", kind="voice",
                        action="live_stop", target=session.id,
                        detail=f"turns={len(session.turns)} "
                               f"failures={session.failures}",
                        status="ok")


@voice_router.get("/api/voice/engines")
def get_voice_engines(request: Request):
    """Which local voice engines exist on THIS PC — probed, not
    claimed. ``stt.installed`` / ``tts.installed`` are False with a
    reason + install hint when nothing is installed, so the pane can
    say "not installed yet" instead of pretending local voice works.
    Audio never leaves the PC either way: ``local_only`` is True and
    the engines run local models only (see local_voice.py)."""
    registry = local_voice.get_registry(_settings(request).data_dir)
    return registry.status()


@voice_router.get("/api/voice/echo")
def get_voice_echo(request: Request):
    """The echo guard's measured false-turn rate (2.13).

    Synthetic 5 min of Dot-only audio at the calibrated echo gain
    through EchoGuard, next to the spike's measured baseline
    (8-37 false turns per 5 min with NLMS AEC — verified real from
    spike_selfconv_161440.json). ``synthetic: True`` — the live-room
    re-measurement on the PC is still owed."""
    return local_voice.measure_echo_false_turns()


@voice_router.get("/api/voice/voices")
def list_voices_endpoint(request: Request):
    """Downloaded local Piper voices + the reply-language defaults
    (Phase 6: the per-bot voice picker offers only real voices)."""
    return {
        "voices": local_voice.available_voices(
            _settings(request).data_dir),
        "defaults": dict(local_voice.REPLY_TO_PIPER_VOICE),
    }


class VoiceSpeakRequest(BaseModel):
    text: str
    reply_language: str | None = None
    # Phase 6: speak in this bot's own voice. Empty = the
    # reply-language default, exactly as before.
    bot_id: str | None = None


@voice_router.post("/api/voice/speak")
def speak_voice(body: VoiceSpeakRequest, request: Request):
    """Speak text with the local TTS engine (Piper) — returns WAV
    audio. One turn only, not live conversation. On a missing engine
    or voice, returns ``{"ok": False, ...}`` with the reason + hint
    (repo error style, HTTP 200) so the pane can show the reply text
    + Retry instead of pretending it spoke. The reply text is never
    spoken by a cloud voice: there is no cloud fallback."""
    db = _db(request)
    settings = _settings(request)
    text = (body.text or "").strip()
    if not text:
        return {"ok": False, "error": "Nothing to speak",
                "hint": "Ask Dot something first, then read the reply "
                        "aloud.",
                "retryable": False}
    if len(text) > 5000:
        return {"ok": False, "error": "Reply too long to speak "
                                       "(over 5000 characters)",
                "hint": "Read the reply on screen instead.",
                "retryable": False}
    stored = voice_settings.get_voice_settings(db)
    reply_language = body.reply_language or stored["reply_language"]
    bot_voice = ""
    if body.bot_id:
        bot = bots.get_bot(db, body.bot_id)
        if bot is None:
            return {"ok": False,
                    "error": f"bot {body.bot_id} not found",
                    "hint": "Pick a bot from the roster, then read "
                            "aloud again.",
                    "retryable": False, "text_to_read": text}
        bot_voice = bot.get("voice") or ""
    try:
        voice_id = local_voice.resolve_bot_voice(
            bot_voice, reply_language)
        registry = local_voice.get_registry(settings.data_dir)
        wav = registry.tts.synthesize(text, voice_id)
    except local_voice.VoiceError as exc:
        audit.log_event(db, actor=access.request_actor(request),
                        kind="voice", action="speak",
                        target=reply_language, detail=exc.reason,
                        status="failed")
        result = exc.as_dict()
        result["text_to_read"] = text
        return result
    audit.log_event(db, actor=access.request_actor(request),
                    kind="voice", action="speak", target=reply_language,
                    detail=(f"voice={voice_id} chars={len(text)}"
                            + (f" bot={body.bot_id}"
                               if body.bot_id else "")),
                    status="ok")
    return Response(content=wav, media_type="audio/wav",
                    headers={"Content-Disposition":
                             'inline; filename="dot-reply.wav"'})


# Raw PCM16 mono 16 kHz in the request body (what the pane captures),
# or a 16-bit PCM WAV. 10 MB cap ≈ 5 min of audio — a PTT turn is
# seconds, so anything bigger is a mistake, not a turn.
_MAX_TRANSCRIBE_BYTES = 10 * 1024 * 1024


@voice_router.post("/api/voice/transcribe")
async def transcribe_voice(request: Request):
    """Transcribe one PTT turn with the local STT engine
    (faster-whisper small / whisper.cpp). Body is raw PCM16 mono
    16 kHz (``audio/x-pcm16``) or a 16-bit PCM WAV. ``?language=``
    overrides the stored ASR language (BCP-47, e.g. hi-IN); the
    reply language stays separate — Hinglish replies auto-detect.
    On a missing engine, returns ``{"ok": False, ...}`` with the
    reason + hint and any partial transcript, never a fake one.
    The audio is transcribed in memory and never stored."""
    db = _db(request)
    settings = _settings(request)
    stored = voice_settings.get_voice_settings(db)
    asr_language = request.query_params.get("language") or \
        stored["asr_language"]
    try:
        if asr_language not in voice_settings.ASR_LANGUAGES:
            raise local_voice.VoiceError(
                f"asr_language must be one of "
                f"{list(voice_settings.ASR_LANGUAGES)}, "
                f"got '{asr_language}'",
                hint="Pick the ASR language in the Voice pane.",
                retryable=False)
        content_type = request.headers.get("content-type", "")
        body = await request.body()
        if len(body) > _MAX_TRANSCRIBE_BYTES:
            raise local_voice.VoiceError(
                "Audio too long (over 10 MB, ~5 min)",
                hint="Keep a push-to-talk turn short — one question "
                     "at a time.",
                retryable=True)
        if "wav" in content_type:
            pcm = local_voice.wav_to_pcm16(body)
        elif not body:
            raise local_voice.VoiceError(
                "No audio received",
                hint="Hold the button while you speak, then release.",
                retryable=True)
        else:
            pcm = body
        # G40: VAD pre-check — audio with no speech in it never
        # reaches the STT engine (silence / room noise is not a
        # turn). Only for clips >= 1 s: short clips always go to
        # STT, so a quiet first word is never rejected by the gate.
        # On machines without the Silero model this gate is the
        # energy fallback — it may reject very quiet speech, which
        # is one more reason to install the model.
        if len(pcm) >= 32000:
            vad = local_voice.silero_vad.get_vad(settings.data_dir)
            found = vad.classify(pcm)
            if not found.has_speech:
                raise local_voice.VoiceError(
                    "No speech detected in this audio",
                    hint="Hold the button while you speak the whole "
                         "question, then release — and check the mic "
                         "is not muted.",
                    retryable=True)
        whisper_lang = local_voice.resolve_stt_language(
            asr_language, stored["reply_language"])
        registry = local_voice.get_registry(settings.data_dir)
        result = registry.stt.transcribe(pcm, whisper_lang)
    except local_voice.VoiceError as exc:
        audit.log_event(db, actor=access.request_actor(request),
                        kind="voice", action="transcribe",
                        target=asr_language, detail=exc.reason,
                        status="failed")
        return exc.as_dict()
    # V3 confidence repair wire: a low-confidence guess is banned
    # at the API too — repair returns ok=False + "say it again"
    # and empty text, so the pane can never send a guess to chat.
    # Partial repair (some segments heard) keeps the heard text
    # and flags repair_needed so the pane/user can see it.
    repair = bool(result.get("repair_needed"))
    heard = (result.get("text") or "").strip()
    audit.log_event(db, actor=access.request_actor(request),
                    kind="voice", action="transcribe",
                    target=asr_language,
                    detail=(f"chars={len(heard)} repair={repair} "
                            f"reason={result.get('repair_reason', '')}"),
                    status="repair" if repair and not heard else "ok")
    if repair and not heard:
        return {"ok": False, "text": "", "language": None,
                "error": result.get("repair_prompt")
                or "Please say it again.",
                "hint": "Say it again in any language, a little "
                        "closer to the mic.",
                "retryable": True, "repair_needed": True,
                "repair_reason": result.get("repair_reason", ""),
                "partial_transcript": "",
                "asr_language": asr_language,
                "engine": registry.stt.describe.get("engine"),
                "local_only": True}
    return {"ok": True, "text": result["text"],
            "language": result["language"],
            "languages": result.get("languages", []),
            "repair_needed": repair,
            "repair_reason": result.get("repair_reason", ""),
            "repair_prompt": result.get("repair_prompt", ""),
            "confidence": result.get("confidence"),
            "weak_voice": result.get("weak_voice"),
            "asr_language": asr_language,
            "engine": registry.stt.describe.get("engine"),
            "local_only": True}
# --- Vault --------------------------------------------------------------
# Password Vault (Lane A). Saved logins, local only, masked only:
# no route ever returns a password or its ciphertext — list/create/
# delete carry password_masked ("••••••••") and nothing else. The
# password is encrypted at rest (vault.py); the audit event carries
# the site only. Delete is a live delete under Permission Model v2
# rule 4, so it needs TWO confirmations in one request (confirm and
# confirm_again) — one confirm is refused, and the login stays.

vault_router = APIRouter()


class VaultCreate(BaseModel):
    site: str
    username: str
    password: str


class VaultDelete(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


@vault_router.get("/api/vault")
def list_vault(request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    return {"logins": vault.list_logins(db),
            "accounts": vault.list_accounts(db)}


@vault_router.get("/api/vault/names")
def list_vault_names(request: Request):
    """Chunk 4 Secrets card: what is saved, by name only — the site and
    the account name — plus the platform picker data. No password, no
    token, no mask, no id."""
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    names = [{"service": a["site"], "name": a["account_id"]}
             for a in vault.list_accounts(_db(request))]
    return {"names": names, "services": service_catalog.public_list()}


@vault_router.get("/api/vault/services")
def list_vault_services():
    """CV-5: the service catalog the credential card reads its hint
    from. Names, hints and whether a test exists — no URLs, no secrets."""
    return {"services": service_catalog.public_list()}


@vault_router.post("/api/vault")
def create_vault_login(body: VaultCreate, request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    result = vault.create_login(
        db, _settings(request).data_dir,
        body.site, body.username, body.password)
    if not result.get("ok"):
        return result
    login = result["login"]
    audit.log_event(db, actor="user", kind="vault", action="create",
                    target=login["site"], detail="", status="ok")
    return result


class VaultEdit(BaseModel):
    site: str | None = None
    username: str | None = None
    password: str | None = None


@vault_router.put("/api/vault/{login_id}")
def edit_vault_login(login_id: int, body: VaultEdit, request: Request):
    """T11 Secrets: edit one stored login. The audit event carries
    platform + id only (site + username), never the value or its
    length — the response carries the masked login only."""
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    target = vault.get_login(db, login_id)
    if target is None:
        return JSONResponse(
            {"ok": False, "error": f"login {login_id} not found"},
            status_code=404)
    result = vault.edit_login(
        db, _settings(request).data_dir, login_id,
        site=body.site, username=body.username, password=body.password)
    if not result.get("ok"):
        return result
    login = result["login"]
    audit.log_event(db, actor="user", kind="vault", action="edit",
                    target=f"{login['site']} {login['username']}",
                    detail="", status="ok")
    return result


class VaultCardCredential(BaseModel):
    platform: str
    account_id: str
    credential: str
    kind: str = ""


@vault_router.post("/api/vault/card-credential")
def save_vault_card_credential(body: VaultCardCredential,
                               request: Request):
    """T11 Secrets: the API surface a chat card saves a collected
    credential through. The credential value is allowed to appear
    only in the request body and as the argument to the vault write
    call — the response carries the masked account only, and the
    audit event carries platform + id only (detail empty)."""
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    result = vault.save_card_credential(
        db, _settings(request).data_dir, body.platform,
        body.account_id, body.credential)
    if not result.get("ok"):
        return result
    account = result["account"]
    # Token save ho chuka hai. Iske baad ke step (test/record/audit)
    # best-effort hain: inme se koi fail ho to bhi jawab ok jaye —
    # 500 bhejkar card se "nahi hua" bulwana jhooth hoga (Teji,
    # 2026-12-16 dusri baar).
    test = {"status": "untested",
            "message": "Saved — the test could not run; the token is in the vault.",
            "flagged": False}
    try:
        for svc in {body.platform.strip().lower(), account["site"]}:
            credential_skip.clear(db, svc)

        # CV-1: test it. A token that fails is still saved — the
        # result carries a flag, never a silent drop.
        test = credential_check.check(
            account["site"], body.credential, _settings(request))
        credential_check.record(db, account["site"],
                                account["account_id"], test)
        credential_check.record_meta(db, account["site"],
                                     account["account_id"], body.kind)

        # CV-2: a fresh token un-pauses that service.
        paused_svc = auth_pause.service_for_site(account["site"])
        if paused_svc:
            auth_pause.clear(paused_svc)
        audit.log_event(db, actor="user", kind="vault",
                        action="card-save",
                        target=f"{account['site']} {account['account_id']}",
                        detail="", status="ok")
        # The test outcome is its own event (status word only, no
        # secret), so the card-save event keeps its empty detail.
        audit.log_event(db, actor="user", kind="credential",
                        action="test-on-save",
                        target=f"{account['site']} {account['account_id']}",
                        detail=f"test={test['status']}",
                        status="ok" if test["status"] == "works" else "warn")
    except Exception:  # noqa: BLE001 — save ho gaya, jawab ok hi jayega
        pass
    result["test"] = test
    return result


@vault_router.get("/api/vault/credentials")
def list_vault_credentials(request: Request):
    """CV-3: the manage list — service, name, kind, status, last used.
    No secret in any form."""
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    return {"credentials": credential_check.list_view(_db(request))}


@vault_router.post("/api/vault/{login_id}/test")
def test_vault_login(login_id: int, request: Request):
    """CV-3: Test now. The stored secret is decrypted in memory, sent
    only to its own service, and never returned."""
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    found = vault.login_secret(db, _settings(request).data_dir, login_id)
    if found is None:
        return JSONResponse(
            {"ok": False, "error": f"login {login_id} not found"},
            status_code=404)
    site, username, secret = found
    test = credential_check.check(site, secret, _settings(request))
    credential_check.record(db, site, username, test)
    audit.log_event(db, actor="user", kind="credential", action="test-now",
                    target=f"{site} {username}",
                    detail=f"test={test['status']}",
                    status="ok" if test["status"] == "works" else "warn")
    return {"ok": True, "test": test}


class CredentialCancel(BaseModel):
    conversation_id: str
    service: str
    card_id: int | None = None


@chat_router.post("/api/credentials/cancel")
def cancel_credential_card(body: CredentialCancel, request: Request):
    """CV-6: the user pressed Cancel on a credential card. No secret is
    ever in this request or its answer."""
    res = credential_skip.cancel(
        _db(request), _settings(request), body.conversation_id,
        body.service, body.card_id, actor=access.request_actor(request))
    if not res.get("ok"):
        return JSONResponse({"ok": False, "error": res["error"]},
                            status_code=res.get("status", 200))
    return res


@vault_router.delete("/api/vault/{login_id}")
def delete_vault_login(login_id: int, body: VaultDelete | None = None,
                       request: Request = None):
    db = _db(request)
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    target = vault.get_login(db, login_id)
    if target is None:
        return JSONResponse(
            {"ok": False, "error": f"login {login_id} not found"},
            status_code=404)
    if not (body and body.confirm and body.confirm_again):
        audit.log_event(db, actor="user", kind="vault",
                        action="delete_denied", target=target["site"],
                        detail="delete needs two confirmations",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "deleting a login needs two confirmations:"
                      " confirm and confirm_again"},
            status_code=400)
    result = vault.delete_login(db, login_id)
    if not result.get("ok"):
        return result
    credential_check.forget(db, target["site"], target["username"])
    audit.log_event(db, actor="user", kind="vault", action="delete",
                    target=target["site"], detail="", status="ok")
    return result




# --- MCP servers / Connectors / Local API (lane G) -------------------------
# 14.1 MCP servers plug in as tools (mcp__<server>__<tool>); 8.1 Gmail
# is the first connector (Calendar 8.2 + Outlook/IMAP 8.3 are planned
# follow-ups on the same interface); 8.12 is the local API other apps
# on this PC use, with the same desktop-token auth as the rest.
#
# Gate rules, same as everywhere else in v2:
# - Adding an MCP server needs approved=True (the add card shows it
#   first). Removing one needs two confirmations.
# - A Gmail draft / send through this API NEVER executes at once: it
#   opens a pending approval (to + subject on the card) and returns
#   needs_approval + the approval id. Approving it in Approvals (or
#   POST /api/approvals/{id}/approve) runs it through tools.run_tool.
#   Dot never sends an email without that explicit approval.
# - Reads (Gmail search / read, MCP tool list) run at once.
# - Local API routes are desktop-only: another app on the PC proves
#   itself with the desktop token, like the chat pane does.

mcp_router = APIRouter()
connectors_router = APIRouter()
local_router = APIRouter()


class MCPServerAdd(BaseModel):
    name: str
    transport: str
    command: list[str] | None = None
    args: list[str] | None = None
    env_names: list[str] | None = None
    url: str | None = None
    read_only_tools: list[str] | None = None
    approved: bool = False


class MCPServerRemove(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


class MCPToolCall(BaseModel):
    arguments: dict | None = None


class MCPPresetAdd(BaseModel):
    approved: bool = False
    scan_status: str = ""


@mcp_router.get("/api/mcp/servers")
def list_mcp_servers_endpoint(request: Request):
    return {"servers": mcp_servers.list_servers(_settings(request))}


@mcp_router.get("/api/mcp/presets")
def list_mcp_presets_endpoint(request: Request):
    return {"presets": mcp_servers.list_presets()}


@mcp_router.post("/api/mcp/presets/{preset_id}/add")
def add_mcp_preset_endpoint(preset_id: str, body: MCPPresetAdd,
                            request: Request):
    denied = _local_only(request, "MCP preset install")
    if denied is not None:
        return denied
    scan_status = ""
    if body.approved:
        preset = next((x for x in mcp_servers.list_presets()
                       if x.get("id") == preset_id), None)
        if preset is not None:
            import hashlib
            manifest = json.dumps(preset, sort_keys=True)
            digest = hashlib.sha256(
                manifest.encode("utf-8")).hexdigest()[:12]
            folder = (Path(_settings(request).data_dir)
                      / "plugin-scans" / "mcp-presets"
                      / f"{preset_id}-{digest}")
            folder.mkdir(parents=True, exist_ok=True)
            source = folder / "preset.json"
            source.write_text(manifest, encoding="utf-8")
            scan = plugin_loader.scan_skill(
                source, folder / "scan-report.json")
            if scan.blocked:
                result = {"ok": False,
                          "error": f"SkillSpector scan blocked: {scan.reason}"}
                audit.log_event(
                    _db(request), actor="user", kind="mcp",
                    action="add_preset", target=preset_id,
                    detail=str(result["error"])[:500], status="blocked")
                return result
            scan_status = "safe"
    result = mcp_servers.add_preset(
        _settings(request), preset_id, approved=body.approved,
        scan_status=scan_status)
    audit.log_event(
        _db(request), actor="user", kind="mcp", action="add_preset",
        target=preset_id,
        detail=str(result.get("error") or "")[:500],
        status="ok" if result.get("ok") else "failed")
    return result


@mcp_router.post("/api/mcp/servers")
def add_mcp_server_endpoint(body: MCPServerAdd, request: Request):
    denied = _local_only(request, "MCP server install")
    if denied is not None:
        return denied
    result = mcp_servers.add_server(
        _settings(request), name=body.name, transport=body.transport,
        command=body.command, args=body.args, env_names=body.env_names,
        url=body.url, read_only_tools=body.read_only_tools,
        approved=body.approved)
    audit.log_event(
        _db(request), actor="user", kind="mcp", action="add_server",
        target=body.name,
        detail=str(result.get("error") or "")[:500],
        status="ok" if result.get("ok") else "failed")
    return result


@mcp_router.post("/api/mcp/servers/{name}/enable")
def enable_mcp_server_endpoint(name: str, request: Request):
    denied = _local_only(request, "MCP server changes")
    if denied is not None:
        return denied
    result = mcp_servers.set_server_enabled(_settings(request), name, True)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="mcp",
                        action="enable_server", target=name, detail="",
                        status="ok")
    return result


@mcp_router.post("/api/mcp/servers/{name}/pin")
def pin_mcp_server_endpoint(name: str, request: Request):
    """The user approves the server's tools as they are now."""
    denied = _local_only(request, "MCP server changes")
    if denied is not None:
        return denied
    result = mcp_servers.pin_server_tools(_settings(request), name)
    audit.log_event(_db(request), actor="user", kind="mcp",
                    action="pin_server", target=name,
                    detail=str(result.get("error") or "")[:300],
                    status="ok" if result.get("ok") else "failed")
    return result


@mcp_router.post("/api/mcp/servers/{name}/disable")
def disable_mcp_server_endpoint(name: str, request: Request):
    denied = _local_only(request, "MCP server changes")
    if denied is not None:
        return denied
    result = mcp_servers.set_server_enabled(_settings(request), name, False)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="mcp",
                        action="disable_server", target=name, detail="",
                        status="ok")
    return result


# --- Permissions (trust & honesty, lane L) ------------------------------
# Per-tool and per-site permission rules (v2 items 5.9, 13.4). Written
# ONLY by the user through these token-protected routes — never by the
# model, never by page or file content (no tool writes them). A site
# can never grant itself a power: "allow" never bypasses the approval
# gate for a change; it only means "no extra block". Every change is
# audit-logged (rule only, never content).

permissions_router = APIRouter()


class PermissionSet(BaseModel):
    mode: str


@permissions_router.get("/api/permissions")
def list_permissions_endpoint(request: Request):
    return permissions.list_permissions(_db(request))


@permissions_router.put("/api/permissions/tools/{tool}")
def set_tool_permission_endpoint(tool: str, body: PermissionSet,
                                request: Request):
    db = _db(request)
    result = permissions.set_tool_mode(db, tool, body.mode)
    if result.get("ok"):
        audit.log_event(db, actor="user", kind="permission",
                        action="set-tool", target=f"{tool}={body.mode}",
                        detail="", status="ok")
    return result


@permissions_router.delete("/api/permissions/tools/{tool}")
def delete_tool_permission_endpoint(tool: str, request: Request):
    db = _db(request)
    result = permissions.delete_tool_rule(db, tool)
    audit.log_event(db, actor="user", kind="permission",
                    action="delete-tool", target=tool, detail="",
                    status="ok")
    return result


@permissions_router.put("/api/permissions/sites/{site}/{tool}")
def set_site_permission_endpoint(site: str, tool: str, body: PermissionSet,
                                request: Request):
    db = _db(request)
    result = permissions.set_site_mode(db, site, tool, body.mode)
    if result.get("ok"):
        audit.log_event(db, actor="user", kind="permission",
                        action="set-site",
                        target=f"{site}:{tool}={body.mode}", detail="",
                        status="ok")
    return result


@mcp_router.delete("/api/mcp/servers/{name}")
def remove_mcp_server_endpoint(name: str, body: MCPServerRemove | None = None,
                               request: Request = None):
    denied = _local_only(request, "MCP server removal")
    if denied is not None:
        return denied
    result = mcp_servers.remove_server(
        _settings(request), name,
        confirm=bool(body.confirm) if body else False,
        confirm_again=bool(body.confirm_again) if body else False)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="mcp",
                        action="remove_server", target=name, detail="",
                        status="ok")
    return result


@mcp_router.get("/api/mcp/servers/{name}/tools")
def list_mcp_server_tools_endpoint(name: str, request: Request):
    return mcp_servers.list_server_tools(_settings(request), name)


@mcp_router.post("/api/mcp/servers/{name}/tools/{tool}/call")
def call_mcp_tool_endpoint(name: str, tool: str, body: MCPToolCall | None = None,
                           request: Request = None):
    denied = _local_only(request, "MCP tool call")
    if denied is not None:
        return denied
    # A direct call from the desktop IS the user doing it themselves,
    # so it runs without a card — same rule as POST /api/tools/run.
    # The chat path is different: there the gate opens a card first.
    result = mcp_servers.call_tool(
        _settings(request), mcp_servers.dot_tool_name(name, tool),
        (body.arguments if body else None) or {})
    audit.log_event(
        _db(request), actor=access.request_actor(request), kind="mcp",
        action="call_tool", target=f"{name}/{tool}", detail="",
        status="ok" if result.get("ok") else "failed")
    return result


# --- Connectors -------------------------------------------------------------

@connectors_router.get("/api/connectors")
def list_connectors_endpoint(request: Request):
    return {"connectors": connectors.list_connectors(
        _settings(request), _db(request))}


@connectors_router.get("/api/connectors/gmail/status")
def gmail_status_endpoint(request: Request):
    return gmail.status(_settings(request), _db(request))


@connectors_router.post("/api/connectors/gmail/ping")
def gmail_ping_endpoint(request: Request):
    """D0 proof: one read-only call + an audit row."""
    return gmail.ping(_settings(request), _db(request))


@connectors_router.get("/api/connectors/gmail/connect")
def gmail_connect_endpoint(request: Request):
    denied = _local_only(request, "Gmail connect")
    if denied is not None:
        return denied
    return gmail.start_connect(_settings(request))


@connectors_router.get("/api/connectors/gmail/callback")
def gmail_callback_endpoint(request: Request, code: str = "",
                            state: str = ""):
    # Google redirects the user's own browser here after sign-in.
    # The browser holds the desktop cookie (token-gated like every
    # /api/ route); if it does not, the page says to reload Dot and
    # press Connect again instead of failing silently.
    result = gmail.finish_connect(_settings(request), _db(request),
                                  code, state)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="connector",
                        action="gmail_connect",
                        target=result.get("account") or "", detail="",
                        status="ok")
        body = ("<h1>Gmail connected</h1><p>Dot can now read, search, "
                "draft and (with your approval each time) send Gmail as "
                f"{result.get('account') or 'your account'}.</p>"
                "<p>You can close this tab and go back to Dot.</p>")
    else:
        body = (f"<h1>Gmail sign-in failed</h1><p>{result.get('error', '')}"
                "</p><p>Go back to Dot's Connectors pane and press "
                "Connect again.</p>")
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>ORA dot — Gmail</title></head><body "
        "style='font-family:sans-serif;max-width:560px;margin:60px auto'>"
        f"{body}</body></html>")


class GmailDisconnect(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


@connectors_router.post("/api/connectors/gmail/disconnect")
def gmail_disconnect_endpoint(body: GmailDisconnect, request: Request):
    denied = _local_only(request, "Gmail disconnect")
    if denied is not None:
        return denied
    result = gmail.disconnect(_settings(request), _db(request),
                              confirm=body.confirm,
                              confirm_again=body.confirm_again)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="connector",
                        action="gmail_disconnect", target="gmail",
                        detail="", status="ok")
    return result


@connectors_router.get("/api/connectors/gmail/search")
def gmail_search_endpoint(request: Request, q: str = "",
                          max_results: int = 10):
    result = gmail.get_service(
        _settings(request), _db(request)).search(q, max_results=max_results)
    return result


@connectors_router.get("/api/connectors/gmail/messages/{message_id}")
def gmail_read_endpoint(message_id: str, request: Request):
    return gmail.get_service(
        _settings(request), _db(request)).get_message(message_id)


class GmailCompose(BaseModel):
    to: str
    subject: str = ""
    body: str = ""


def _gmail_gated(request: Request, tool: str, args: dict) -> dict:
    """A Gmail draft/send from the API: open the approval card, do
    NOT execute. Returns needs_approval + approval id; the user
    approves it in Approvals, which runs it through tools.run_tool."""
    db = _db(request)
    what, why, files, kind = gates.describe_tool_call(tool, args)
    approval = gates.create_approval(
        db, tool=tool, args=args, what=what, why=why, files=files,
        kind=kind, source="api", run_id=None, conversation_id=None)
    audit.log_event(db, actor=access.request_actor(request),
                    kind="connector", action=f"{tool}_needs_approval",
                    target=str(args.get("to", ""))[:200], detail="",
                    status="pending")
    return {"ok": False, "needs_approval": True,
            "approval_id": approval["id"], "approval": approval,
            "error": "needs approval — approve this exact action in "
                     "Approvals before anything is drafted or sent"}


@connectors_router.post("/api/connectors/gmail/drafts")
def gmail_draft_endpoint(body: GmailCompose, request: Request):
    denied = _local_only(request, "Gmail draft")
    if denied is not None:
        return denied
    return _gmail_gated(request, "gmail_draft", {
        "to": body.to, "subject": body.subject, "body": body.body})


@connectors_router.post("/api/connectors/gmail/send")
def gmail_send_endpoint(body: GmailCompose, request: Request):
    denied = _local_only(request, "Gmail send")
    if denied is not None:
        return denied
    return _gmail_gated(request, "gmail_send", {
        "to": body.to, "subject": body.subject, "body": body.body})


# --- Google Calendar (Phase 4, item 8.2) -------------------------------------
# Same shape as Gmail above: connect opens Google's own sign-in
# (same desktop OAuth client, calendar scopes), reads run at once,
# and a create opens the approval card instead of executing.

@connectors_router.get("/api/connectors/google-calendar/status")
def calendar_status_endpoint(request: Request):
    return google_calendar.status(_settings(request), _db(request))


@connectors_router.get("/api/connectors/google-calendar/connect")
def calendar_connect_endpoint(request: Request):
    denied = _local_only(request, "Google Calendar connect")
    if denied is not None:
        return denied
    return google_calendar.start_connect(_settings(request))


@connectors_router.get("/api/connectors/google-calendar/callback")
def calendar_callback_endpoint(request: Request, code: str = "",
                               state: str = ""):
    # Google redirects the user's own browser here after sign-in,
    # exactly like the Gmail callback.
    result = google_calendar.finish_connect(
        _settings(request), _db(request), code, state)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="connector",
                        action="google_calendar_connect",
                        target=result.get("account") or "", detail="",
                        status="ok")
        body = ("<h1>Google Calendar connected</h1><p>Dot can now "
                "see your upcoming events and, with your approval "
                "each time, add new ones as "
                f"{result.get('account') or 'your account'}. "
                "Upcoming events will also appear in Dot's chat "
                "before they start.</p>"
                "<p>You can close this tab and go back to Dot.</p>")
    else:
        body = (f"<h1>Google Calendar sign-in failed</h1>"
                f"<p>{result.get('error', '')}</p>"
                "<p>Go back to Dot's Connectors pane and press "
                "Connect again.</p>")
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>ORA dot — Google Calendar</title></head><body "
        "style='font-family:sans-serif;max-width:560px;margin:60px auto'>"
        f"{body}</body></html>")


class CalendarDisconnect(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


@connectors_router.post("/api/connectors/google-calendar/disconnect")
def calendar_disconnect_endpoint(body: CalendarDisconnect,
                                 request: Request):
    denied = _local_only(request, "Google Calendar disconnect")
    if denied is not None:
        return denied
    result = google_calendar.disconnect(
        _settings(request), _db(request),
        confirm=body.confirm, confirm_again=body.confirm_again)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="connector",
                        action="google_calendar_disconnect",
                        target="google-calendar", detail="", status="ok")
    return result


@connectors_router.get("/api/connectors/google-calendar/events")
def calendar_events_endpoint(request: Request, days_ahead: int = 7,
                             q: str = "", max_results: int = 25):
    return google_calendar.get_service(
        _settings(request), _db(request)).list_events(
            days_ahead=days_ahead, query=q, max_results=max_results)


class CalendarCreate(BaseModel):
    title: str
    start: str
    end: str = ""
    description: str = ""
    location: str = ""


@connectors_router.post("/api/connectors/google-calendar/events")
def calendar_create_endpoint(body: CalendarCreate, request: Request):
    """Create an event from the API: open the approval card, do NOT
    execute. The user approves it in Approvals, which runs it
    through tools.run_tool — same rule as a Gmail send."""
    denied = _local_only(request, "Google Calendar create")
    if denied is not None:
        return denied
    db = _db(request)
    args = {"title": body.title, "start": body.start, "end": body.end,
            "description": body.description, "location": body.location}
    what, why, files, kind = gates.describe_tool_call(
        "calendar_create_event", args)
    approval = gates.create_approval(
        db, tool="calendar_create_event", args=args, what=what,
        why=why, files=files, kind=kind, source="api", run_id=None,
        conversation_id=None)
    audit.log_event(db, actor=access.request_actor(request),
                    kind="connector",
                    action="calendar_create_event_needs_approval",
                    target=str(body.title)[:200], detail="",
                    status="pending")
    return {"ok": False, "needs_approval": True,
            "approval_id": approval["id"], "approval": approval,
            "error": "needs approval — approve this exact event in "
                     "Approvals before anything is created"}


# --- Local API (other apps on this PC) --------------------------------------

class LocalChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None


class WebhookAdd(BaseModel):
    url: str
    event: str = "chat_done"


class WebhookDelete(BaseModel):
    confirm: bool = False
    confirm_again: bool = False


async def _execute_local_run(app, run) -> None:
    """A local-API chat run: same worker as chat, then tell the
    registered loopback webhooks what happened (never the tokens,
    never a secret — reply text only, to a loopback URL)."""
    await _execute_run(app, run)
    result = (run.public().get("result") or {})
    # A dead webhook never fails chat.
    with contextlib.suppress(sqlite3.Error):
        await asyncio.to_thread(
            local_api.notify_webhooks, app.state.db, "chat_done", {
                "run_id": run.id,
                "conversation_id": run.conversation_id,
                "status": run.status,
                "reply": result.get("reply"),
            })


@local_router.get("/api/local/status")
def local_status_endpoint(request: Request):
    denied = _local_only(request, "Local API")
    if denied is not None:
        return denied
    return local_api.local_status(_settings(request), _db(request))


@local_router.post("/api/local/chat", status_code=202)
async def local_chat_endpoint(body: LocalChatRequest, request: Request):
    denied = _local_only(request, "Local API chat")
    if denied is not None:
        return denied
    registry: RunRegistry = request.app.state.runs
    run = registry.create(
        message=body.message,
        conversation_id=body.conversation_id,
        skill=None,
        actor=access.request_actor(request),
    )
    registry.start(run, _execute_local_run(request.app, run))
    return run.public()


@local_router.get("/api/local/webhooks")
def list_webhooks_endpoint(request: Request):
    denied = _local_only(request, "Local API webhooks")
    if denied is not None:
        return denied
    return {"webhooks": local_api.list_webhooks(_db(request))}


@local_router.post("/api/local/webhooks")
def add_webhook_endpoint(body: WebhookAdd, request: Request):
    denied = _local_only(request, "Local API webhooks")
    if denied is not None:
        return denied
    result = local_api.register_webhook(_db(request), body.url, body.event)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="local_api",
                        action="webhook_add", target=body.url, detail="",
                        status="ok")
    return result


@local_router.delete("/api/local/webhooks/{webhook_id}")
def delete_webhook_endpoint(webhook_id: int, body: WebhookDelete | None = None,
                            request: Request = None):
    denied = _local_only(request, "Local API webhooks")
    if denied is not None:
        return denied
    result = local_api.delete_webhook(
        _db(request), webhook_id,
        confirm=bool(body.confirm) if body else False,
        confirm_again=bool(body.confirm_again) if body else False)
    if result.get("ok"):
        audit.log_event(_db(request), actor="user", kind="local_api",
                        action="webhook_delete", target=str(webhook_id),
                        detail="", status="ok")
    return result


# --- Phase 2: inbound webhook receiver (triggers) ---------------------------
# MausBot's 127.0.0.1:8800 pattern, on Dot's own server (same port,
# no new process): only /api/hooks/health + /api/hooks/<path> are
# exposed, and neither takes the desktop token — each hook has its
# own secret, shown once at creation. The routes enforce loopback
# themselves (the middleware also allows the tunnel hostname, so a
# hook must never trust the middleware's host check alone). A
# webhook POST runs the trigger synchronously and returns the run
# result; the event is recorded before the run, so a slow model
# turn or a caller timeout never loses the firing.

def _hook_is_loopback(request: Request) -> bool:
    # Phase 0: the peer address decides, never the Host header — a
    # remote caller can forge Host: localhost, and behind the
    # tunnel the peer is loopback, so forwarded headers disqualify.
    if access.is_test_client(request):
        return True
    return (access.peer_host(request) in access.LOOPBACK_HOSTS
            and not access.via_proxy(request))


@local_router.get("/api/hooks/health")
def hook_health_endpoint(request: Request):
    if not _hook_is_loopback(request):
        return JSONResponse(
            {"ok": False, "error": "webhooks are loopback only"},
            status_code=403)
    return {"ok": True, "service": "ora-dot-hooks"}


@local_router.post("/api/hooks/{path}")
async def hook_fire_endpoint(path: str, request: Request):
    if not _hook_is_loopback(request):
        return JSONResponse(
            {"ok": False, "error": "webhooks are loopback only"},
            status_code=403)
    db = _db(request)
    trigger = triggers.get_trigger_by_webhook_path(db, path)
    presented = (request.headers.get("X-Dot-Hook-Secret")
                 or request.query_params.get("secret"))
    # Unknown path and wrong secret answer the SAME 401, so a
    # prober cannot tell a missing hook from a wrong secret.
    if trigger is None or not triggers.verify_webhook_secret(
            db, trigger["id"], presented):
        return JSONResponse(
            {"ok": False, "error": "unknown webhook or wrong secret"},
            status_code=401)
    try:
        payload = await request.json()
    except (ValueError, TypeError):
        payload = {"raw": (await request.body()).decode(
            "utf-8", errors="replace")[:2000]}
    result = await triggers.fire_webhook_trigger(
        db, _settings(request), _adapter(request), trigger,
        request.app.state.skills, payload)
    audit.log_event(db, actor="trigger", kind="trigger",
                    action="webhook_fire", target=trigger["name"],
                    detail=f"path=/{path}, status="
                           f"{result.get('status', 'ok')}",
                    status=result.get("status", "ok"))
    return {"ok": True, "trigger_id": trigger["id"], "run": result}


@permissions_router.delete("/api/permissions/sites/{site}/{tool}")
def delete_site_permission_endpoint(site: str, tool: str, request: Request):
    db = _db(request)
    result = permissions.delete_site_rule(db, site, tool)
    audit.log_event(db, actor="user", kind="permission",
                    action="delete-site", target=f"{site}:{tool}",
                    detail="", status="ok")
    return result


# --- Autonomy mode (trust & honesty, lane L; presentation spec 24) -----
# The mode pill in the status strip. The user's standing approval for
# changes — see gates.py for the ladder and the never-auto-run rules.
# Default "ask"; deny rules always win; deletes always need two
# confirmations. Changing the mode is audit-logged.

@permissions_router.get("/api/autonomy/mode")
def get_autonomy_mode_endpoint(request: Request):
    mode = gates.get_autonomy_mode(_db(request))
    return {"mode": mode, "label": gates.AUTONOMY_LABELS[mode],
            "modes": [{"value": m, "label": gates.AUTONOMY_LABELS[m]}
                      for m in gates.AUTONOMY_MODES]}


@permissions_router.put("/api/autonomy/mode")
def set_autonomy_mode_endpoint(body: PermissionSet, request: Request):
    db = _db(request)
    result = gates.set_autonomy_mode(db, body.mode)
    if result.get("ok"):
        audit.log_event(db, actor="user", kind="permission",
                        action="set-autonomy", target=f"mode={body.mode}",
                        detail="", status="ok")
    return result


# --- Model integrity (trust & honesty, lane L) --------------------------
# Model file hash / signature check (v2 item 9.10). The pin is the
# digest Ollama reports for the model the user trusts; verify compares
# it again before every load (see models.py — a mismatch refuses the
# load). Pinning is the user's explicit act; an unpinned model is
# never blocked by surprise.

integrity_router = APIRouter()


@integrity_router.get("/api/models/{name}/integrity")
def get_model_integrity_endpoint(name: str, request: Request):
    adapter = _adapter(request)
    verify = getattr(adapter, "verify_model", None)
    if verify is None:
        # A test double / non-Ollama adapter cannot verify digests:
        # say so honestly instead of crashing the route.
        return {"ok": False, "verified": False,
                "reason": "this adapter cannot verify model digests"}
    return verify(name)


@integrity_router.post("/api/models/{name}/pin")
def pin_model_endpoint(name: str, request: Request):
    db = _db(request)
    result = model_integrity.pin_model(
        _settings(request), _adapter(request), name)
    if result.get("ok"):
        audit.log_event(db, actor="user", kind="model",
                        action="pin", target=name,
                        detail=f"digest={result['digest'][:19]}…",
                        status="ok")
    return result


@integrity_router.delete("/api/models/{name}/pin")
def unpin_model_endpoint(name: str, request: Request):
    db = _db(request)
    result = model_integrity.unpin_model(_settings(request), name)
    audit.log_event(db, actor="user", kind="model", action="unpin",
                    target=name, detail="", status="ok")
    return result


@integrity_router.get("/api/models/pins")
def list_model_pins_endpoint(request: Request):
    return {"pins": model_integrity.list_pins(_settings(request))}
# --- Windows Hello ------------------------------------------------------------
# Dot v2, lane F (items 13.9 / 9.7 / 9.9). The OS prompt is the only
# proof of presence: POST /api/hello/verify runs it and, when it
# passes, issues a one-time token (scope-bound, 120 s, single-use).
# Approvals, the vault unlock, the wipe, and Recall snapshots each
# consume a token of their own scope — a token for one can never
# authorise another. Turning a protection ON is refused while Hello
# is unavailable (it would block every approval with no way back),
# and requires a fresh "settings" token when Hello is available
# (proof the prompt works before it starts gating anything).
# Nothing here stores or logs biometric data — the OS returns a
# yes/no, and Dot keeps only the random token in process memory.

hello_router = APIRouter()


def _hello_status_payload(request: Request) -> dict:
    db = _db(request)
    verifier = hello.app_verifier(request.app.state)
    vault_locked = (
        hello.hello_required(db, hello.PREF_HELLO_VAULT)
        and not hello.vault_unlock_state(request.app.state).is_unlocked())
    return {
        "available": verifier.available(),
        "available_reason": verifier.available_reason(),
        "platform": sys.platform,
        "hello_approvals": hello.hello_required(db, hello.PREF_HELLO_APPROVALS),
        "hello_vault": hello.hello_required(db, hello.PREF_HELLO_VAULT),
        "recall_opt_in": hello.hello_required(db, hello.PREF_RECALL_OPT_IN),
        "vault_locked": vault_locked,
        "vault_unlocked": not vault_locked,
        # G39: is the vault key file DPAPI-wrapped on this PC?
        "dpapi_available": dpapi.is_available(),
        "vault_key_wrapped": vault.vault_key_wrapped(
            _settings(request).data_dir),
    }


@hello_router.get("/api/hello/status")
def hello_status(request: Request):
    return _hello_status_payload(request)


class HelloVerifyRequest(BaseModel):
    scope: str = "approval"
    message: str | None = None


_HELLO_MESSAGES = {
    "approval": "Approve this action in ORA Dot",
    "vault": "Unlock the ORA Dot vault",
    "wipe": "Delete all ORA Dot data",
    "recall": "Use Recall snapshots in ORA Dot",
    "settings": "Change ORA Dot security settings",
}


@hello_router.post("/api/hello/verify")
def verify_hello(body: HelloVerifyRequest, request: Request):
    db = _db(request)
    scope = body.scope
    if scope not in hello.HELLO_SCOPES:
        return JSONResponse(
            {"ok": False, "error": f"unknown hello scope: {scope}"},
            status_code=400)
    verifier = hello.app_verifier(request.app.state)
    if not verifier.available():
        return JSONResponse(
            {"ok": False, "error": verifier.available_reason(),
             "reason": "unavailable"},
            status_code=503)
    result = verifier.verify(
        body.message or _HELLO_MESSAGES.get(scope, "Confirm in ORA Dot"))
    if not result.ok:
        audit.log_event(db, actor="user", kind="hello",
                        action="verify_failed", target=scope,
                        detail=f"reason={result.reason}", status="denied")
        return JSONResponse(
            {"ok": False, "error": result.detail,
             "reason": result.reason},
            status_code=403)
    token = hello.verification_store(request.app.state).issue(scope)
    audit.log_event(db, actor="user", kind="hello", action="verify_ok",
                    target=scope, detail="", status="ok")
    return {"ok": True, "token": token, "scope": scope,
            "expires_in": hello.TOKEN_TTL_SECONDS}


class HelloSettingsRequest(BaseModel):
    hello_approvals: bool | None = None
    hello_vault: bool | None = None
    recall_opt_in: bool | None = None
    hello_token: str | None = None


@hello_router.post("/api/hello/settings")
def update_hello_settings(body: HelloSettingsRequest, request: Request):
    db = _db(request)
    verifier = hello.app_verifier(request.app.state)
    store = hello.verification_store(request.app.state)
    wanted = (
        (hello.PREF_HELLO_APPROVALS, body.hello_approvals),
        (hello.PREF_HELLO_VAULT, body.hello_vault),
        (hello.PREF_RECALL_OPT_IN, body.recall_opt_in),
    )
    # Turning a protection ON needs proof Hello works — one fresh
    # "settings" token covers the whole request. Turning one OFF
    # never needs proof. While Hello is unavailable, turning ON is
    # refused outright — it would lock the action with no way back.
    turning_on = [key for key, value in wanted
                  if value is True and not hello.hello_required(db, key)]
    if turning_on:
        if not verifier.available():
            return JSONResponse(
                {"ok": False,
                 "error": "Windows Hello is not available on this PC — "
                          "switching this on would block the action with "
                          "no way to pass the check. Set up Windows Hello "
                          "first."},
                status_code=503)
        if not store.consume(body.hello_token, "settings"):
            return JSONResponse(
                {"ok": False,
                 "error": "Windows Hello check needed — run the Hello "
                          "prompt first, then switch this on."},
                status_code=403)
    for key, value in wanted:
        if value is None:
            continue
        # Turning Recall OFF deletes every stored snapshot at once:
        # snapshots exist only under the opt-in.
        if key == hello.PREF_RECALL_OPT_IN and value is False:
            deleted = recall.delete_all_snapshots(db)
            if deleted:
                audit.log_event(db, actor="user", kind="recall",
                                action="opt_out_purge", target="",
                                detail=f"deleted={deleted}", status="ok")
        hello.set_hello_preference(db, key, bool(value))
        audit.log_event(db, actor="user", kind="hello",
                        action="settings", target=key,
                        detail="on" if value else "off", status="ok")
    return {"ok": True, **_hello_status_payload(request)}




class VaultUnlockRequest(BaseModel):
    hello_token: str | None = None


@hello_router.post("/api/vault/unlock")
def unlock_vault(body: VaultUnlockRequest | None = None,
                 request: Request = None):
    db = _db(request)
    if not hello.hello_required(db, hello.PREF_HELLO_VAULT):
        # Hello is not switched on for the vault: it is already open.
        return {"ok": True, "unlocked": True,
                "note": "Windows Hello is not switched on for the vault — "
                        "it is already open."}
    token = body.hello_token if body else None
    if not hello.verification_store(request.app.state).consume(
            token, "vault"):
        audit.log_event(db, actor="user", kind="vault",
                        action="unlock_denied", target="",
                        detail="hello_required", status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "Windows Hello check needed — run the Hello prompt "
                      "first, then unlock the vault."},
            status_code=403)
    hello.vault_unlock_state(request.app.state).unlock()
    audit.log_event(db, actor="user", kind="vault", action="unlock",
                    target="", detail="", status="ok")
    return {"ok": True, "unlocked": True,
            "unlock_seconds": hello.VAULT_UNLOCK_SECONDS}


@hello_router.post("/api/vault/lock")
def lock_vault(request: Request):
    hello.vault_unlock_state(request.app.state).lock()
    audit.log_event(_db(request), actor="user", kind="vault",
                    action="lock", target="", detail="", status="ok")
    return {"ok": True, "unlocked": False}


def _vault_locked_response(request: Request):
    """423 when hello_vault is on and the vault is locked, else None.
    Every vault route (logins, TOTP, notes) calls this first."""
    db = _db(request)
    if hello.hello_required(db, hello.PREF_HELLO_VAULT) and not \
            hello.vault_unlock_state(request.app.state).is_unlocked():
        return JSONResponse(
            {"ok": False,
             "error": "The vault is locked — unlock it with Windows "
                      "Hello first."},
            status_code=423)
    return None


# --- Vault: TOTP + secure notes -------------------------------------------
# Lane F, item 13.10. Same key, same rules as logins: the secret /
# body is encrypted at rest and never returned; only the current
# 6-digit TOTP code (or a note body on an explicit get) is shown.
# Delete needs the v2 double-confirm. All routes are vault-locked
# when hello_vault is on.

class VaultTotpCreate(BaseModel):
    site: str
    username: str
    secret: str


@vault_router.get("/api/vault/totp")
def list_vault_totp(request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    return {"totp": vault.list_totp(_db(request))}


@vault_router.post("/api/vault/totp")
def create_vault_totp(body: VaultTotpCreate, request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    result = vault.create_totp(
        db, _settings(request).data_dir,
        body.site, body.username, body.secret)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="vault", action="totp_create",
                    target=result["totp"]["site"], detail="", status="ok")
    return result


@vault_router.get("/api/vault/totp/{totp_id}/code")
def vault_totp_code(totp_id: int, request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    result = vault.totp_code(db, _settings(request).data_dir, totp_id)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    # The audit event carries the site only — never the code.
    audit.log_event(db, actor="user", kind="vault", action="totp_code",
                    target=result["totp"]["site"], detail="", status="ok")
    return result


@vault_router.delete("/api/vault/totp/{totp_id}")
def delete_vault_totp(totp_id: int, body: VaultDelete | None = None,
                     request: Request = None):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    target = vault.get_totp(db, totp_id)
    if target is None:
        return JSONResponse(
            {"ok": False, "error": f"totp entry {totp_id} not found"},
            status_code=404)
    if not (body and body.confirm and body.confirm_again):
        audit.log_event(db, actor="user", kind="vault",
                        action="delete_denied", target=target["site"],
                        detail="delete needs two confirmations",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "deleting a TOTP entry needs two confirmations:"
                      " confirm and confirm_again"},
            status_code=400)
    result = vault.delete_totp(db, totp_id)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="vault", action="totp_delete",
                    target=target["site"], detail="", status="ok")
    return result


class VaultNoteCreate(BaseModel):
    title: str
    body: str


@vault_router.get("/api/vault/notes")
def list_vault_notes(request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    return {"notes": vault.list_notes(_db(request))}


@vault_router.post("/api/vault/notes")
def create_vault_note(body: VaultNoteCreate, request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    result = vault.create_note(
        db, _settings(request).data_dir, body.title, body.body)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="vault", action="note_create",
                    target=result["note"]["title"], detail="", status="ok")
    return result


@vault_router.get("/api/vault/notes/{note_id}")
def get_vault_note(note_id: int, request: Request):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    note = vault.get_note(_db(request), _settings(request).data_dir, note_id)
    if note is None:
        return JSONResponse(
            {"ok": False, "error": f"note {note_id} not found"},
            status_code=404)
    return {"note": note}


@vault_router.delete("/api/vault/notes/{note_id}")
def delete_vault_note(note_id: int, body: VaultDelete | None = None,
                      request: Request = None):
    locked = _vault_locked_response(request)
    if locked is not None:
        return locked
    db = _db(request)
    row = db.query_one(
        "SELECT id, title FROM vault_notes WHERE id = ?", (note_id,))
    if row is None:
        return JSONResponse(
            {"ok": False, "error": f"note {note_id} not found"},
            status_code=404)
    if not (body and body.confirm and body.confirm_again):
        audit.log_event(db, actor="user", kind="vault",
                        action="delete_denied", target=row["title"],
                        detail="delete needs two confirmations",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "deleting a secure note needs two confirmations:"
                      " confirm and confirm_again"},
            status_code=400)
    result = vault.delete_note(db, note_id)
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="vault", action="note_delete",
                    target=row["title"], detail="", status="ok")
    return result


# --- Recall snapshots -----------------------------------------------------
# Lane F, item 9.7. There is NO capture engine: Dot does not watch
# the screen or record anything on its own. These routes are the
# gate a future capture feature must pass — record, list, and read
# all refuse unless Recall is opted in AND a fresh Hello token
# (scope "recall", header X-Hello-Token) was consumed for the call.
# Delete needs the v2 double-confirm plus a Hello token.

recall_router = APIRouter()


def _recall_token(request: Request) -> str | None:
    return request.headers.get("x-hello-token")


class RecallSnapshotCreate(BaseModel):
    kind: str
    summary: str
    content: str
    hello_token: str | None = None


@recall_router.post("/api/recall/snapshots")
def create_recall_snapshot(body: RecallSnapshotCreate, request: Request):
    db = _db(request)
    token = body.hello_token or _recall_token(request)
    verified = hello.verification_store(request.app.state).consume(
        token, "recall")
    result = recall.record_snapshot(
        db, _settings(request).data_dir,
        body.kind, body.summary, body.content,
        hello_verified=verified)
    if not result.get("ok"):
        status = 403 if "Hello check" in result["error"] else 400
        return JSONResponse(result, status_code=status)
    audit.log_event(db, actor="user", kind="recall", action="record",
                    target=body.kind, detail="", status="ok")
    return result


@recall_router.get("/api/recall/snapshots")
def list_recall_snapshots(request: Request):
    db = _db(request)
    verified = hello.verification_store(request.app.state).consume(
        _recall_token(request), "recall")
    result = recall.list_snapshots(db, hello_verified=verified)
    if not result.get("ok"):
        status = 403 if "Hello check" in result["error"] else 400
        return JSONResponse(result, status_code=status)
    return result


@recall_router.get("/api/recall/snapshots/{snapshot_id}")
def get_recall_snapshot(snapshot_id: int, request: Request):
    db = _db(request)
    verified = hello.verification_store(request.app.state).consume(
        _recall_token(request), "recall")
    result = recall.get_snapshot(
        db, _settings(request).data_dir, snapshot_id,
        hello_verified=verified)
    if not result.get("ok"):
        if "not found" in result["error"]:
            return JSONResponse(result, status_code=404)
        status = 403 if "Hello check" in result["error"] else 400
        return JSONResponse(result, status_code=status)
    return result


@recall_router.delete("/api/recall/snapshots/{snapshot_id}")
def delete_recall_snapshot(snapshot_id: int,
                          body: VaultDelete | None = None,
                          request: Request = None):
    db = _db(request)
    if not (body and body.confirm and body.confirm_again):
        return JSONResponse(
            {"ok": False,
             "error": "deleting a snapshot needs two confirmations:"
                      " confirm and confirm_again"},
            status_code=400)
    verified = hello.verification_store(request.app.state).consume(
        _recall_token(request), "recall")
    if not verified:
        return JSONResponse(
            {"ok": False,
             "error": "A Windows Hello check is needed before a Recall "
                      "snapshot can be deleted."},
            status_code=403)
    result = recall.delete_snapshot(db, snapshot_id)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    audit.log_event(db, actor="user", kind="recall", action="delete",
                    target=result["snapshot"]["kind"], detail="",
                    status="ok")
    return result


# --- Delete everything ----------------------------------------------------
# Lane F, item 9.9. One click in Settings (two confirmations in the
# request, per v2 rule 4) wipes ALL of Dot's data — see wipe.py for
# exactly what goes and what stays. When hello_approvals is on, a
# fresh Hello token (scope "wipe") is required too.

data_router = APIRouter()


class WipeRequest(BaseModel):
    confirm: bool = False
    confirm_again: bool = False
    hello_token: str | None = None


@data_router.post("/api/data/wipe")
def wipe_data(body: WipeRequest, request: Request):
    db = _db(request)
    if not (body and body.confirm and body.confirm_again):
        audit.log_event(db, actor="user", kind="data",
                        action="wipe_denied", target="",
                        detail="wipe needs two confirmations",
                        status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "deleting everything needs two confirmations:"
                      " confirm and confirm_again"},
            status_code=400)
    if hello.hello_required(db, hello.PREF_HELLO_APPROVALS) and not hello.verification_store(request.app.state).consume(
            body.hello_token, "wipe"):
        audit.log_event(db, actor="user", kind="data",
                        action="wipe_denied", target="",
                        detail="hello_required", status="denied")
        return JSONResponse(
            {"ok": False,
             "error": "Windows Hello check needed — run the Hello "
                      "prompt first, then delete everything."},
            status_code=403)
    # Logged BEFORE the wipe — the row itself is wiped, by design.
    # The returned summary is the durable record.
    audit.log_event(db, actor="user", kind="data", action="wipe",
                    target="", detail="full wipe", status="ok")
    return wipe.wipe_all(db, _settings(request).data_dir)
