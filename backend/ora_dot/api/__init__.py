"""API routers for ORA dot (Phase 1 slice + Phase 3 memory/documents/notes
+ Phase 5 owner setup / device pairing)."""

import asyncio
import json
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from .. import access, agent, audit, browser, browser_agent, chat_history, citations, context, documents, gates, gui, local_voice, media, memory, notes, pairing, plugin_loader, profile, projects, prompts, scheduler, skills, tokenizer, tools, vault, voice_settings
from ..voice import BargeInController, measure_barge_in_latency
from ..autopilot import autopilot_router
from ..config import Settings
from ..database import Database
from ..models import OllamaAdapter
from ..runs import RunRegistry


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
    return {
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
            out.append({
                "name": name,
                "size": m.get("size"),
                "modified_at": m.get("modified_at"),
                "details": m.get("details"),
                # Part E G28: the context window for THIS model
                # (8b vs 14b vs 1.7b differ), not one constant.
                "parameter_size": param_size,
                "num_ctx": settings.num_ctx_for(name, param_size),
            })
        return {"models": out}
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        return {"models": [], "error": str(e)}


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
    try:
        installed = [m.get("name", "") for m in adapter.list_models()]
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        return JSONResponse(
            {"error": f"cannot list installed models: {e}"}, status_code=502)
    match = None
    if name in installed:
        match = name
    else:
        # A bare family name ("qwen3") matches only when exactly one
        # installed tag belongs to it — never pick silently between
        # two quants.
        prefixed = [m for m in installed if m.startswith(name + ":")]
        if len(prefixed) == 1:
            match = prefixed[0]
    if match is None:
        return JSONResponse(
            {"error": f"model '{name}' is not installed; "
                      f"installed: {', '.join(installed) or 'none'}"},
            status_code=400)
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


class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None
    skill: str | None = None
    # Temporary (incognito) chat: the turn runs, but nothing is
    # stored — no conversation, no messages, no audit events for it.
    temporary: bool = False


chat_router = APIRouter()


async def _execute_run(app, run) -> None:
    """Worker task for one chat run. Runs the agent loop under the
    one-active-run slot, then records the terminal state.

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
    run.status = "running"
    try:
        async with registry.slot():
            result = await agent.run_chat_async(
                db, settings, adapter, run.message, run.conversation_id,
                skill_name=run.skill,
                skill_registry=app.state.skills,
                actor=run.actor, run=run,
                persist=run.persist,
            )
            if result.get("status") == "cancelled":
                run.mark_cancelled()
            else:
                run.mark_done(result)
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
                try:
                    asyncio.create_task(context.refresh_summary_if_needed(
                        db, settings, adapter, run.conversation_id,
                        list(run.dropped_history)))
                except Exception:  # noqa: BLE001 — background, never fatal
                    pass
    except asyncio.CancelledError:
        # Task cancelled (Stop). If the run already completed, the
        # mark refuses and the completed state stands. Lane A (1.15):
        # the partial reply is kept with the marker, never dropped.
        if run.mark_cancelled():
            if run.user_message_saved and run.conversation_id:
                agent.save_message(db, run.conversation_id, "assistant",
                                   agent.cancel_note(run.partial_reply))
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
        if run.mark_error(str(e)):
            audit.log_event(db, actor=run.actor, kind="chat", action="reply",
                            target=run.conversation_id or run.id,
                            detail=f"run failed: {e}", status="failed")


@chat_router.post("/api/chat", status_code=202)
async def chat(body: ChatRequest, request: Request):
    """Start a chat run. Returns the run at once — the reply arrives by
    polling GET /api/chat/runs/{run_id}. The old synchronous reply is
    gone on purpose: a 68-second answer with no Stop was the P0 finding
    this endpoint fixes."""
    registry: RunRegistry = request.app.state.runs
    run = registry.create(
        message=body.message,
        conversation_id=body.conversation_id,
        skill=body.skill,
        actor=access.request_actor(request),
        persist=not body.temporary,
    )
    registry.start(run, _execute_run(request.app, run))
    return run.public()


@chat_router.get("/api/chat/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    run = request.app.state.runs.get(run_id)
    if run is None:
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
    if run is None:
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)

    async def _events():
        sent = ""
        sent_trace = ""
        last_ping = time.monotonic()
        yield ": connected\n\n"
        while True:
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
            if run.status in ("done", "cancelled", "error"):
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
    empty list."""
    db = _db(request)
    try:
        return {"conversations": projects.list_conversations(
            db, project_id=project_id, state=state)}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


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



@chat_router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request):
    db = _db(request)
    settings = _settings(request)
    row = db.query_one(
        "SELECT id, title, summary, project_id, temporary, pinned, "
        "archived, trashed, parent_id, created_at, updated_at "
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
    # current model's own window.
    usage = context.context_usage(
        "", history, summary,
        settings.num_ctx_for(settings.model),
        settings.context_reserve_tokens,
        counter=tokenizer.get_counter(settings.data_dir, settings.model))
    return {
        "id": row["id"],
        "title": row["title"],
        "project_id": row["project_id"],
        "temporary": bool(row["temporary"]),
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "trashed": bool(row["trashed"]),
        "parent_id": row["parent_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "summary": summary,
        "message_count": len(history),
        "messages": agent.get_history_with_ids(db, conversation_id),
        "context": usage,
    }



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
                user_text: str, skill: str | None = None) -> dict:
    """Start a fresh run with user_text in an existing conversation
    (edit / regenerate). The caller already truncated the history
    from the re-run message onward, so run_chat_async saves this
    text as the new user message and re-reads the kept history."""
    registry: RunRegistry = request.app.state.runs
    run = registry.create(
        message=user_text,
        conversation_id=conversation_id,
        skill=skill,
        actor=access.request_actor(request),
    )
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
    agent.truncate_from(db, conversation_id, last_user["id"])
    return _rerun_from(db, request, conversation_id, last_user["content"])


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
    agent.truncate_from(db, conversation_id, message_id)
    return _rerun_from(db, request, conversation_id, text)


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


class ToolRequest(BaseModel):
    tool: str
    args: dict = {}


tools_router = APIRouter()


@tools_router.post("/api/tools/run")
def run_tool_endpoint(body: ToolRequest, request: Request):
    return tools.run_tool(
        _db(request), _settings(request), body.tool, body.args,
        actor=access.request_actor(request),
    )


audit_router = APIRouter()


@audit_router.get("/api/audit")
def get_audit(limit: int = 100, offset: int = 0, request: Request = None):
    db = _db(request)
    return {"events": audit.list_events(db, limit=limit, offset=offset),
            "total": audit.count_events(db)}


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

browser_router = APIRouter()


@browser_router.get("/api/browser/status")
def get_browser_status(request: Request):
    return browser.browser_status(_settings(request))


@browser_router.post("/api/browser/close")
def close_browser_endpoint(request: Request):
    return browser.close_browser(_db(request), _settings(request))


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


@pairing_router.post("/api/pairing/claim")
def claim_code(body: PairingClaim, request: Request):
    db = _db(request)
    result = pairing.claim_pairing_code(db, body.code, body.device_name)
    if not result.get("ok"):
        # 10.5: a failed claim leaves a trace — never the code tried.
        audit.log_event(db, actor="pairing", kind="auth",
                        action="claim_denied", target="/api/pairing/claim",
                        detail="wrong, used, or expired code", status="denied")
        return result
    device = result["device"]
    audit.log_event(db, actor="user", kind="pairing", action="claim",
                    target=device["name"], detail="", status="ok")
    # The token is also set as a cookie, so the phone's browser sends
    # it on every later request by itself.
    response = JSONResponse(result)
    response.set_cookie(
        access.DEVICE_COOKIE, result["token"],
        httponly=True, samesite="lax", path="/",
    )
    return response


@pairing_router.get("/api/pairing/devices")
def list_paired_devices(request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"error": "device list is only visible on this computer"},
            status_code=403,
        )
    return {"devices": pairing.list_devices(_db(request))}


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
    return result


@memory_router.post("/api/memory/{item_id}/approve")
def approve_memory(item_id: int, request: Request):
    result = memory.approve_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    audit.log_event(_db(request), actor="user", kind="memory", action="approve",
                    target=item["key"], detail=f"content_chars={len(item['content'])}", status="ok")
    return result


@memory_router.delete("/api/memory/{item_id}")
def delete_memory(item_id: int, request: Request):
    result = memory.delete_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    audit.log_event(_db(request), actor="user", kind="memory", action="delete",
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
# — approving executes it at once and opens the 60-second Undo window.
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


def _approval_executor(db, settings, actor):
    """The function that runs an approved tool call, with the gate
    already satisfied — the approval itself is the authority."""
    def run(tool: str, args: dict) -> dict:
        return tools.run_tool(
            db, settings, tool, args, actor=actor,
            gate=gates.Gate(origin="approved"))
    return run


class ApproveRequest(BaseModel):
    """POST /api/approvals/{id}/approve body. credential_authorized
    is the user's explicit checkbox on the approval card — True only
    when the user ticked "allow using my login for this step". It is
    never set by the model; a missing body means False.
    dont_ask_again is the user's explicit "Approve + don't ask this
    kind again" — it stores a standing grant for this exact tool +
    target, only when the execution succeeds and the tool is
    grantable (never deletes, shell, browser/GUI, credentials)."""
    credential_authorized: bool = False
    dont_ask_again: bool = False


@approvals_router.post("/api/approvals/{approval_id}/approve")
def approve_approval_endpoint(approval_id: int, request: Request,
                              body: ApproveRequest | None = None):
    db = _db(request)
    settings = _settings(request)
    actor = access.request_actor(request)
    return gates.approve(
        db, settings, approval_id, actor=actor,
        executor=_approval_executor(db, settings, actor),
        credential_authorized=bool(
            body.credential_authorized) if body else False,
        dont_ask_again=bool(body.dont_ask_again) if body else False)


class RejectRequest(BaseModel):
    """POST /api/approvals/{id}/reject body. reason is the user's own
    words from "Deny with reason" — optional, stored in the audit
    log (local only) so the refusal is on the record."""
    reason: str | None = None


@approvals_router.post("/api/approvals/{approval_id}/reject")
def reject_approval_endpoint(approval_id: int, request: Request,
                             body: RejectRequest | None = None):
    return gates.reject(
        _db(request), approval_id,
        actor=access.request_actor(request),
        reason=body.reason if body else None,
        settings=_settings(request))


@approvals_router.post("/api/approvals/{approval_id}/undo")
def undo_approval_endpoint(approval_id: int, request: Request):
    return gates.undo(_db(request), _settings(request), approval_id,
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


class TaskUpdate(BaseModel):
    name: str | None = None
    instruction: str | None = None
    schedule_kind: str | None = None
    schedule_value: str | None = None
    enabled: bool | None = None


@tasks_router.get("/api/tasks")
def list_tasks_endpoint(request: Request):
    return {"tasks": scheduler.list_tasks(_db(request))}


@tasks_router.post("/api/tasks")
def create_task_endpoint(body: TaskCreate, request: Request):
    return scheduler.create_task(
        _db(request), name=body.name, instruction=body.instruction,
        schedule_kind=body.schedule_kind,
        schedule_value=body.schedule_value)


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
        schedule_value=body.schedule_value, enabled=body.enabled)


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


class BrowserAgentSecretRequest(BaseModel):
    name: str
    value: str


class BrowserAgentResumeRequest(BaseModel):
    note: str | None = None


async def _execute_agent_run(app, run_id: int, first_message: str,
                             chat_run) -> None:
    """Worker task for one browser-agent run. Drives the turns under
    the one-active-run slot, so it never fights a chat run for the GPU.
    The terminal state is set by browser_agent.drive_run itself. A
    Stop cancels this task (the registry attached it to chat_run)."""
    registry: RunRegistry = app.state.runs
    db: Database = app.state.db
    settings: Settings = app.state.settings
    adapter: OllamaAdapter = app.state.adapter
    try:
        async with registry.slot():
            await browser_agent.drive_run(
                db, settings, adapter, run_id, first_message,
                chat_run=chat_run)
    except asyncio.CancelledError:
        browser_agent.stop_run(db, run_id)
        raise
    except Exception as e:  # noqa: BLE001 — a run must never die silently
        browser_agent.stop_run(db, run_id)
        audit.log_event(db, actor="browser-agent", kind="browser-agent",
                        action="failed", target=f"run {run_id}",
                        detail=f"run failed: {e}", status="failed")


@browser_agent_router.post("/api/browser-agent/run", status_code=202)
async def start_browser_agent_run(body: BrowserAgentRunRequest,
                                  request: Request):
    """Start a browser-agent run. Returns the run at once — poll
    GET /api/browser-agent/runs/{id} for steps and the Done card."""
    db = _db(request)
    settings = _settings(request)
    task = (body.task or "").strip()
    if not task:
        return JSONResponse({"error": "task is empty"}, status_code=400)
    driver = settings.browser_driver
    if driver == "browser-use":
        browser.configure_browser_use_driver(
            settings,
            allowed_domains=browser_agent.extract_domains(task, settings),
            secrets={},
            kind=body.kind or "chromium",
            headless=True if body.headless is None else body.headless)
    row = browser_agent.create_run(db, task, driver=driver)
    registry: RunRegistry = request.app.state.runs
    chat_run = registry.create(
        message=task, conversation_id=None,
        skill="browser-agent", actor="browser-agent")
    registry.start(chat_run, _execute_agent_run(
        request.app, row["id"], task, chat_run))
    return row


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
    then resume the run."""
    from ..browser_use_driver import is_secret_placeholder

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
    return {"ok": True, "run_id": run_id, "name": name}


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
    """
    controller = BargeInController()
    latency = measure_barge_in_latency(reps=10)
    gate = controller.gate
    return {
        "available": True,
        "engine": "two-stage energy-gated barge-in (voice.py, draft PR #15)",
        "state": controller.state,
        "live_mic": False,
        "live_conversation": False,
        "gate": {
            "margin_db": gate.margin_db,
            "consecutive_frames": gate.consecutive,
            "echo_gain": gate.echo_gain,
            "min_mic_rms": gate.min_mic_rms,
        },
        "latency": latency.as_dict(),
        "note": ("Engine measured on synthetic audio only. Live "
                 "conversation needs a working ASR + TTS engine on the "
                 "PC and a live-mic test — not wired yet."),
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


class VoiceSpeakRequest(BaseModel):
    text: str
    reply_language: str | None = None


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
    try:
        voice_id = local_voice.resolve_tts_voice(reply_language)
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
                    detail=f"voice={voice_id} chars={len(text)}",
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
    audit.log_event(db, actor=access.request_actor(request),
                    kind="voice", action="transcribe",
                    target=asr_language,
                    detail=f"chars={len(result['text'])}",
                    status="ok")
    return {"ok": True, "text": result["text"],
            "language": result["language"],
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
    return {"logins": vault.list_logins(_db(request))}


@vault_router.post("/api/vault")
def create_vault_login(body: VaultCreate, request: Request):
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


@vault_router.delete("/api/vault/{login_id}")
def delete_vault_login(login_id: int, body: VaultDelete | None = None,
                       request: Request = None):
    db = _db(request)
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
    audit.log_event(db, actor="user", kind="vault", action="delete",
                    target=target["site"], detail="", status="ok")
    return result


