"""File-card downloads — one download endpoint for every file card
(spec 5b: Drop Inbox exports, browser downloads, media outputs, and
chat exports all use the same FileCard, so they all download the
same way).

Routes (all under /api/files, token-gated by the access middleware
like every other /api route — the desktop cookie authenticates the
browser's own download click):
  GET /download?path=... — the file bytes, as an attachment.
  GET /info?path=...     — {name, path, size_bytes, exists} metadata.

Safety: only files under the app's own output roots are servable —
the downloads folder, the Drop Inbox exports folder, the media
folder, and the workspace. Anything else (including a path that
escapes a root via ".." or a symlink) is refused, and the two
protected files (the desktop token and the database) are refused
even inside those roots. A missing file is a 404, not an invented
success. No file is ever served without the user tapping Download
on its card — nothing here auto-downloads.
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from .. import drop_inbox, media
from ..config import Settings
from ..tools import _is_protected

files_router = APIRouter()


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _allowed_roots(settings: Settings) -> list[Path]:
    return [
        Path(settings.downloads_dir).resolve(),
        drop_inbox.exports_dir(settings).resolve(),
        media.media_dir(settings).resolve(),
        Path(settings.workdir).resolve(),
    ]


def _resolve_servable(settings: Settings, raw_path: str) -> tuple[Path | None, str | None]:
    """Resolve ``raw_path`` to a servable file, or (None, error)."""
    if not raw_path:
        return None, "no path given"
    try:
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = Path(settings.workdir) / candidate
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None, "path cannot be resolved"
    if _is_protected(settings, resolved):
        return None, "this file is never downloadable"
    roots = _allowed_roots(settings)
    if not any(resolved == root or root in resolved.parents for root in roots):
        return None, "file is outside the folders Dot serves"
    return resolved, None


@files_router.get("/api/files/download")
def download_file(path: str, request: Request):
    settings = _settings(request)
    resolved, error = _resolve_servable(settings, path)
    if error is not None or resolved is None:
        return JSONResponse({"error": error or "not servable"},
                            status_code=403)
    if not resolved.is_file():
        return JSONResponse({"error": "file not found"}, status_code=404)
    return FileResponse(
        resolved,
        filename=resolved.name,
        media_type="application/octet-stream",
    )


@files_router.get("/api/files/info")
def file_info(path: str, request: Request):
    settings = _settings(request)
    resolved, error = _resolve_servable(settings, path)
    if error is not None or resolved is None:
        return JSONResponse({"error": error or "not servable"},
                            status_code=403)
    if not resolved.is_file():
        return {"name": resolved.name, "path": str(resolved),
                "size_bytes": 0, "exists": False}
    return {"name": resolved.name, "path": str(resolved),
            "size_bytes": resolved.stat().st_size, "exists": True}
