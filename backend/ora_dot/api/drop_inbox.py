"""Drop Inbox API — one user-chosen local folder, read-only.

Routes (all under /api/drop-inbox):
  GET    /status            — config + new-item badge count
  POST   /configure         — pick the folder (desktop only; not set = pilot off)
  POST   /intake            — pause / resume intake
  POST   /scan              — reconcile the folder (detect arrivals)
  GET    /items             — queue bookkeeping (metadata only, no content)
  GET    /items/{id}        — one item's metadata
  POST   /items/{id}/read   — explicit read: numbered passages, version rechecked
  POST   /items/{id}/draft  — draft only when asked (instruction in body)
  POST   /items/{id}/approve— approve the exact draft; opens the 1-min reversal window
  POST   /export            — stage an export (nothing written yet)
  POST   /export/{id}/commit— commit after the reversal window; bytes verified
  POST   /export/{id}/cancel— Stop inside the window; nothing written
  DELETE /items/{id}        — dismiss from the queue (source file untouched)

Audit events carry metadata only (item id, filename, state) — never
file contents, instruction text, or draft text. Dot never sends
anything: an export lands in <data_dir>/exports/ and the user sends
it themselves.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import access, audit, drop_inbox
from ..config import Settings
from ..database import Database
from ..models import OllamaAdapter


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _adapter(request: Request) -> OllamaAdapter:
    return request.app.state.adapter


def _audit(request: Request, action: str, target: str, detail: str, status: str = "ok"):
    audit.log_event(_db(request), actor=access.request_actor(request),
                    kind="drop-inbox", action=action, target=target,
                    detail=detail, status=status)


drop_inbox_router = APIRouter()


class ConfigureRequest(BaseModel):
    folder: str


class IntakeRequest(BaseModel):
    enabled: bool


class DraftRequest(BaseModel):
    instruction: str


class ApproveRequest(BaseModel):
    destination: str | None = None


class ExportRequest(BaseModel):
    item_id: int
    filename: str


@drop_inbox_router.get("/api/drop-inbox/status")
def get_status(request: Request):
    db = _db(request)
    cfg = drop_inbox.get_config(db)
    settings = _settings(request)
    folder = cfg["folder"] or settings.drop_inbox_folder
    return {
        "configured": bool(folder),
        "folder": folder,
        "folder_set_by": "config" if cfg["folder"] else (
            "env" if settings.drop_inbox_folder else "not set"),
        "enabled": cfg["enabled"],
        "supported_types": list(drop_inbox.SUPPORTED_SUFFIXES),
        "new_count": drop_inbox.new_count(db),
        "exports_dir": str(drop_inbox.exports_dir(settings)),
    }


@drop_inbox_router.post("/api/drop-inbox/configure")
def configure(body: ConfigureRequest, request: Request):
    if not access.is_local_host(request):
        return JSONResponse(
            {"ok": False, "error": "the drop folder is only picked on this computer"},
            status_code=403,
        )
    result = drop_inbox.configure_folder(_db(request), body.folder)
    if result.get("ok"):
        _audit(request, "configure", body.folder,
               "drop folder set; intake stays paused until enabled")
    return result


@drop_inbox_router.post("/api/drop-inbox/intake")
def set_intake(body: IntakeRequest, request: Request):
    if not access.is_local_host(request):
        return JSONResponse(
            {"ok": False, "error": "intake is only changed on this computer"},
            status_code=403,
        )
    result = drop_inbox.set_intake_enabled(_db(request), body.enabled)
    if result.get("ok"):
        _audit(request, "resume" if body.enabled else "pause", "",
               "intake resumed" if body.enabled else "intake paused; queue kept")
    return result


@drop_inbox_router.post("/api/drop-inbox/scan")
def scan(request: Request):
    result = drop_inbox.scan_folder(_db(request), _settings(request))
    if result.get("ok") and result.get("new"):
        _audit(request, "scan", "",
               f"{result['new']} new item(s) noticed")
    return result


@drop_inbox_router.get("/api/drop-inbox/items")
def list_items(state: str | None = None, request: Request = None):
    return {"items": drop_inbox.list_items(_db(request), state)}


@drop_inbox_router.get("/api/drop-inbox/items/{item_id}")
def get_item(item_id: int, request: Request):
    item = drop_inbox.get_item(_db(request), item_id)
    if item is None:
        return JSONResponse({"error": f"drop inbox item {item_id} not found"},
                            status_code=404)
    return {"item": item}


@drop_inbox_router.post("/api/drop-inbox/items/{item_id}/read")
def read_item(item_id: int, request: Request):
    result = drop_inbox.read_item(_db(request), item_id)
    if result.get("ok"):
        _audit(request, "read", result["item"]["filename"],
               f"item {item_id} read at user request")
    return result


@drop_inbox_router.post("/api/drop-inbox/items/{item_id}/draft")
def draft_item(item_id: int, body: DraftRequest, request: Request):
    result = drop_inbox.generate_draft(
        _db(request), _settings(request), _adapter(request), item_id,
        body.instruction)
    if result.get("ok"):
        draft = result["draft"]
        _audit(request, "draft", draft["source_filename"],
               f"item {item_id} draft {draft['draft_id']} "
               f"score {result['score']['score']} "
               f"({result['score']['passed']} passed, "
               f"{result['score']['failed']} failed, "
               f"{result['score']['pending']} pending)")
    return result


@drop_inbox_router.post("/api/drop-inbox/items/{item_id}/approve")
def approve_item(item_id: int, body: ApproveRequest, request: Request):
    result = drop_inbox.approve_draft(_db(request), item_id, body.destination)
    if result.get("ok"):
        _audit(request, "approve", f"item {item_id}",
               f"draft {result['draft_id']} approved; "
               f"reversal window closes {result['reversal_closes_at']}")
    return result


@drop_inbox_router.post("/api/drop-inbox/export")
def stage_export(body: ExportRequest, request: Request):
    result = drop_inbox.request_export(
        _db(request), _settings(request), body.item_id, body.filename)
    if result.get("ok"):
        _audit(request, "export-staged", f"item {body.item_id}",
               f"export {result['export_id']} staged to "
               f"{result['destination']}; commits after {result['commit_after']}")
    return result


@drop_inbox_router.post("/api/drop-inbox/export/{export_id}/commit")
def commit(export_id: str, request: Request):
    result = drop_inbox.commit_export(_db(request), export_id)
    if result.get("ok"):
        _audit(request, "export", result["destination"],
               f"export {export_id} committed; exported, not sent")
    return result


@drop_inbox_router.post("/api/drop-inbox/export/{export_id}/cancel")
def cancel(export_id: str, request: Request):
    result = drop_inbox.cancel_export(_db(request), export_id)
    if result.get("ok"):
        _audit(request, "export-cancel", export_id,
               "staged export cancelled in the reversal window; nothing written")
    return result


@drop_inbox_router.delete("/api/drop-inbox/items/{item_id}")
def dismiss(item_id: int, request: Request):
    result = drop_inbox.dismiss_item(_db(request), item_id)
    if result.get("ok"):
        _audit(request, "dismiss", result["item"]["filename"],
               f"item {item_id} dismissed from the queue; source file untouched")
    return result
