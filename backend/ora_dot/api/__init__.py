"""API routers for ORA dot (Phase 1 slice + Phase 3 memory/documents/notes
+ Phase 5 owner setup / device pairing)."""

import asyncio
import re
import sys
import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .. import access, agent, audit, browser, browser_agent, citations, documents, dpapi, gates, gui, hello, media, memory, notes, pairing, plugin_loader, profile, recall, scheduler, skills, tools, vault, voice_settings, wipe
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
    return {
        "status": "ok",
        "app": "ora-dot",
        "model": _settings(request).model,
        "ollama_available": adapter.is_available(),
        "ollama_url": _settings(request).ollama_url,
        "audit_events": audit.count_events(_db(request)),
        # P0: read-only scheduler status for the UI indicator.
        "scheduler_enabled": bool(_settings(request).scheduler_enabled),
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
    return {"approvals": gates.list_approvals(_db(request), status)}


@approvals_router.get("/api/approvals/{approval_id}")
def get_approval_endpoint(approval_id: int, request: Request):
    found = gates.get_approval(_db(request), approval_id)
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
    hello_token is a one-time Windows Hello token (scope
    "approval"), issued by POST /api/hello/verify after the OS
    prompt passes. It is required — and the approval is refused
    without executing — whenever hello_approvals is switched on in
    Settings (hello.py). A missing body means no token."""
    credential_authorized: bool = False
    hello_token: str | None = None


@approvals_router.post("/api/approvals/{approval_id}/approve")
def approve_approval_endpoint(approval_id: int, request: Request,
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
    return gates.approve(
        db, settings, approval_id, actor=actor,
        executor=_approval_executor(db, settings, actor),
        credential_authorized=bool(
            body.credential_authorized) if body else False)


@approvals_router.post("/api/approvals/{approval_id}/reject")
def reject_approval_endpoint(approval_id: int, request: Request):
    return gates.reject(_db(request), approval_id,
                        actor=access.request_actor(request))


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
#   (speechSynthesis / SpeechRecognition) — no local TTS/ASR engine
#   runs on the PC yet (Nov 23 spike: 0 of 3 TTS engines work), so
#   there is no backend speak/transcribe endpoint to fake.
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
    return {"logins": vault.list_logins(_db(request))}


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
    audit.log_event(db, actor="user", kind="vault", action="delete",
                    target=target["site"], detail="", status="ok")
    return result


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
    if hello.hello_required(db, hello.PREF_HELLO_APPROVALS):
        if not hello.verification_store(request.app.state).consume(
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


