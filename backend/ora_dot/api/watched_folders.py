"""Watched folders API — folder -> knowledge base (lane K, 6.3).

Routes (all under /api/watched-folders):
  GET    /                    — watched folders
  POST   /                    — watch a folder (body: folder)
  POST   /{id}/scan           — index new .txt/.md files in it now
  POST   /scan-all            — scan every enabled folder
  POST   /{id}/enable         — turn watching on/off (body: enabled)
  DELETE /{id}                — stop watching (documents stay)

A scan only reads: it registers new files as documents (managed=0)
and never writes, moves, or deletes a file in the folder.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import access, audit, watched_folders
from ..config import Settings
from ..database import Database


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


watched_router = APIRouter()


class WatchRequest(BaseModel):
    folder: str


class EnableRequest(BaseModel):
    enabled: bool


@watched_router.get("/api/watched-folders")
def list_watched_folders(request: Request):
    return {"folders": watched_folders.list_watched(_db(request))}


@watched_router.post("/api/watched-folders")
def add_watched_folder(body: WatchRequest, request: Request):
    db = _db(request)
    out = watched_folders.add_watched(db, body.folder)
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    return out


@watched_router.post("/api/watched-folders/scan-all")
def scan_all_watched_folders(request: Request):
    db = _db(request)
    out = watched_folders.scan_all(db, _settings(request))
    audit.log_event(db, actor=access.request_actor(request),
                    kind="watched-folder", action="scan-all",
                    target="", detail=f"added={out.get('added', 0)}",
                    status="ok")
    return out


@watched_router.post("/api/watched-folders/{folder_id}/scan")
def scan_watched_folder(folder_id: int, request: Request):
    db = _db(request)
    row = watched_folders.get_watched(db, folder_id)
    if row is None:
        return JSONResponse(
            {"error": f"watched folder {folder_id} not found"},
            status_code=404)
    return watched_folders.scan_folder(
        db, _settings(request), row["folder"])


@watched_router.post("/api/watched-folders/{folder_id}/enable")
def enable_watched_folder(folder_id: int, body: EnableRequest,
                          request: Request):
    out = watched_folders.set_enabled(
        _db(request), folder_id, bool(body.enabled))
    if not out.get("ok"):
        return JSONResponse(out, status_code=404)
    return out


@watched_router.delete("/api/watched-folders/{folder_id}")
def delete_watched_folder(folder_id: int, request: Request):
    out = watched_folders.remove_watched(_db(request), folder_id)
    if not out.get("ok"):
        return JSONResponse(out, status_code=404)
    return out
