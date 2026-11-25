"""API routers for ORA dot (Phase 1 slice + Phase 3 memory/documents/notes
+ Phase 5 owner setup / device pairing)."""

import asyncio
import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .. import access, agent, audit, browser, documents, media, memory, notes, pairing, plugin_loader, profile, skills, tools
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
    return {
        "status": "ok",
        "app": "ora-dot",
        "model": _settings(request).model,
        "ollama_available": adapter.is_available(),
        "ollama_url": _settings(request).ollama_url,
        "audit_events": audit.count_events(_db(request)),
    }


@health_router.get("/api/models")
def models(request: Request):
    adapter = _adapter(request)
    try:
        return {"models": adapter.list_models()}
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        return {"models": [], "error": str(e)}


class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None
    skill: str | None = None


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
            )
            if result.get("status") == "cancelled":
                run.mark_cancelled()
            else:
                run.mark_done(result)
    except asyncio.CancelledError:
        # Task cancelled (Stop). If the run already completed, the
        # mark refuses and the completed state stands.
        if run.mark_cancelled():
            if run.user_message_saved and run.conversation_id:
                agent.save_message(db, run.conversation_id, "assistant",
                                   agent.CANCELLED_MARKER)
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
    )
    registry.start(run, _execute_run(request.app, run))
    return run.public()


@chat_router.get("/api/chat/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    run = request.app.state.runs.get(run_id)
    if run is None:
        return JSONResponse({"error": f"run {run_id} not found"}, status_code=404)
    return run.public()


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


@chat_router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request):
    db = _db(request)
    row = db.query_one(
        "SELECT id, title, created_at FROM conversations WHERE id = ?",
        (conversation_id,),
    )
    if row is None:
        return {"error": "conversation not found"}
    return {
        "id": row["id"],
        "title": row["title"],
        "messages": agent.get_history(db, conversation_id),
    }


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
    if not access.is_local_host(request):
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
    if not access.is_local_host(request):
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
        language=body.language)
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
    if not access.is_local_host(request):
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
    if not access.is_local_host(request):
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
    if not access.is_local_host(request):
        return JSONResponse(
            {"error": "device list is only visible on this computer"},
            status_code=403,
        )
    return {"devices": pairing.list_devices(_db(request))}


@pairing_router.post("/api/pairing/devices/{device_id}/revoke")
def revoke_paired_device(device_id: int, request: Request):
    if not access.is_local_host(request):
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
                    target=item["key"], detail=item["content"][:500], status="ok")
    return result


@memory_router.post("/api/memory/{item_id}/approve")
def approve_memory(item_id: int, request: Request):
    result = memory.approve_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    audit.log_event(_db(request), actor="user", kind="memory", action="approve",
                    target=item["key"], detail=item["content"][:500], status="ok")
    return result


@memory_router.delete("/api/memory/{item_id}")
def delete_memory(item_id: int, request: Request):
    result = memory.delete_memory(_db(request), item_id)
    if not result.get("ok"):
        return result
    item = result["item"]
    audit.log_event(_db(request), actor="user", kind="memory", action="delete",
                    target=item["key"], detail=item["content"][:500], status="ok")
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
                    target=note["title"], detail=note["body"][:500], status="ok")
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
                    target=note["title"], detail=note["body"][:500], status="ok")
    return result


@notes_router.delete("/api/notes/{note_id}")
def delete_note(note_id: int, request: Request):
    result = notes.delete_note(_db(request), note_id)
    if not result.get("ok"):
        return result
    note = result["note"]
    audit.log_event(_db(request), actor="user", kind="note", action="delete",
                    target=note["title"], detail=note["body"][:500], status="ok")
    return result


# --- Phase 2: Media Studio -------------------------------------------
# Local creative jobs (banner / image / video / audio). Every job runs
# only because the user asked for it (v2 rule 1) and is audited.
# Mutating endpoints are local-only, like owner setup: the desktop on
# this machine may run them; a remote caller gets 403.

media_router = APIRouter()


def _local_only(request: Request, what: str):
    if not access.is_local_host(request):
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
