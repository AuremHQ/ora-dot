"""Resumable model downloads (Dot v2 lane H, item 10.10).

Two download paths, one rule: an interrupted download resumes
instead of restarting from zero.

1. Ollama pulls (autopilot.py) — re-issuing the pull resumes
   finished layers server-side; the progress row in
   `model_downloads` is the floor the next attempt starts from.
   The pause/resume/cancel endpoints live on the autopilot router.
2. Direct file downloads (this module) — a model file fetched over
   plain HTTP resumes with a real HTTP Range request: the partial
   file (`.part`) stays on disk, the next attempt asks for
   `Range: bytes=<already-have>-` and appends only the rest. A
   server that does not support Range restarts from zero, honestly
   (the state row says so). A finished file is verified against the
   expected SHA-256 when one was given, and only then moved into
   place — a half-written file is never presented as a model.

The `.part` file is the resume state on disk; the `model_downloads`
table is the resume state the UI reads. Both are local only.
"""

import contextlib
import hashlib
import os
import re
import sqlite3
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import access
from .audit import now_iso
from .database import Database, row_to_dict

_CHUNK = 1024 * 256
_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class DownloadError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# model_downloads state (shared with the Ollama pull path)
# ---------------------------------------------------------------------------

def record_download(db: Database, model: str, kind: str, status: str,
                    source_url: str = "", bytes_completed: int = 0,
                    bytes_total: int = 0) -> dict:
    """Upsert one download's state. Returns the stored row."""
    db.execute(
        "INSERT INTO model_downloads (model, kind, status, source_url,"
        " bytes_completed, bytes_total, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(model) DO UPDATE SET kind = excluded.kind,"
        " status = excluded.status, source_url = excluded.source_url,"
        " bytes_completed = excluded.bytes_completed,"
        " bytes_total = excluded.bytes_total,"
        " updated_at = excluded.updated_at",
        (model, kind, status, source_url,
         max(0, int(bytes_completed)), max(0, int(bytes_total)), now_iso()),
    )
    return get_download(db, model)


def get_download(db: Database, model: str) -> dict | None:
    row = db.query_one(
        "SELECT * FROM model_downloads WHERE model = ?", (model,))
    return row_to_dict(row) if row is not None else None


def list_downloads(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT * FROM model_downloads ORDER BY updated_at DESC")
    return [row_to_dict(r) for r in rows]


# ---------------------------------------------------------------------------
# HTTP Range download
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def download_file_resumable(url: str, dest: Path,
                            expected_sha256: str | None = None,
                            on_progress=None, opener=None) -> dict:
    """Download `url` to `dest`, resuming a partial download.

    `dest` is the finished file; the in-progress bytes live in
    `<dest>.part` next to it. Returns {"ok": True, "path", "bytes",
    "resumed_from", "sha256", "resumed": bool}.

    - HEAD first: total size + whether the server speaks Range.
    - A `.part` smaller than the total + `Accept-Ranges: bytes` ->
      GET with `Range: bytes=<have>-`, append only the rest.
    - No Range support (or no total) -> restart from zero, and say
      so in the result ("resumed": False).
    - A `.part` as big as (or bigger than) the total is verified, not
      re-downloaded; a corrupt one is deleted and re-downloaded.
    - SHA-256 mismatch after a full download -> the part is deleted
      and DownloadError is raised; a bad file is never installed.
    - `opener` is injectable for tests: opener(method, url, headers)
      returns a context manager with .status_code, .headers and
      .iter_bytes(). Defaults to httpx.stream (trust_env=False, so
      the sandbox proxy vars cannot break a localhost download).
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.parent / (dest.name + ".part")

    def _open(method, url, headers=None):
        if opener is not None:
            return opener(method, url, headers or {})
        return httpx.stream(method, url, headers=headers or {},
                            timeout=1800.0, trust_env=False,
                            follow_redirects=True)

    total = 0
    supports_range = False
    try:
        with _open("HEAD", url) as r:
            if r.status_code < 400:
                total = int(r.headers.get("content-length") or 0)
                supports_range = (
                    "bytes" in (r.headers.get("accept-ranges") or ""))
    except (httpx.HTTPError, ValueError):
        # A HEAD that fails (some servers refuse it) is not fatal —
        # the GET below still works, just without a known total.
        total, supports_range = 0, False

    have = part.stat().st_size if part.exists() else 0
    if total and have >= total:
        # Already fully downloaded once — verify, don't re-fetch.
        if expected_sha256:
            if _sha256_file(part) != expected_sha256.lower():
                part.unlink()
                have = 0
            else:
                os.replace(part, dest)
                return {"ok": True, "path": str(dest), "bytes": total,
                        "resumed_from": total, "sha256": expected_sha256.lower(),
                        "resumed": True}
        else:
            os.replace(part, dest)
            return {"ok": True, "path": str(dest), "bytes": total,
                    "resumed_from": total,
                    "sha256": _sha256_file(dest), "resumed": True}

    resumed = False
    headers: dict[str, str] = {}
    mode = "wb"
    start_at = 0
    if have > 0 and total and have < total and supports_range:
        headers["Range"] = f"bytes={have}-"
        mode = "ab"
        start_at = have
        resumed = True
    elif have > 0:
        # Cannot resume (no Range, or no total to trust) — restart
        # from zero rather than appending to a stale partial file.
        have = 0

    completed = start_at
    with _open("GET", url, headers) as r:
        if r.status_code not in (200, 206):
            raise DownloadError(
                f"download failed: HTTP {r.status_code} for {url}")
        if r.status_code == 200 and resumed:
            # The server ignored the Range request and sent the whole
            # file: restart from zero instead of corrupting the part.
            mode, completed, resumed = "wb", 0, False
        if not total:
            total = int(r.headers.get("content-length") or 0)
            if resumed:
                total += start_at
        with open(part, mode) as f:
            for chunk in r.iter_bytes(_CHUNK):
                if not chunk:
                    continue
                f.write(chunk)
                completed += len(chunk)
                if on_progress is not None:
                    on_progress({"completed": completed, "total": total})
    if total and completed != total:
        raise DownloadError(
            f"download ended short: got {completed} of {total} bytes")
    if expected_sha256:
        got = _sha256_file(part)
        if got != expected_sha256.lower():
            part.unlink(missing_ok=True)
            raise DownloadError(
                "download failed the SHA-256 check — the file was "
                "deleted, not installed")
    os.replace(part, dest)
    return {"ok": True, "path": str(dest), "bytes": completed,
            "resumed_from": start_at,
            "sha256": _sha256_file(dest), "resumed": resumed}


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

downloads_router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request):
    return request.app.state.settings


@downloads_router.get("/api/models/downloads")
def get_downloads_endpoint(request: Request):
    """Every known download and its resume state — what the Profile
    pane's Model downloads card shows."""
    return {"downloads": list_downloads(_db(request))}


class FileDownloadRequest(BaseModel):
    url: str
    filename: str
    sha256: str | None = None
    consent: bool = False


@downloads_router.post("/api/models/file-download")
def file_download_endpoint(body: FileDownloadRequest, request: Request):
    """Download one model file, resumably. ONLY with explicit user
    consent (the UI shows the URL and size first), ONLY http/https,
    ONLY a bare filename (no directories, no ".."), and ONLY into
    <data_dir>/models. A SHA-256, when given, is verified before the
    file is installed. Desktop-only: a paired phone cannot make
    this PC fetch files."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "file downloads are only possible on this computer"},
            status_code=403,
        )
    if not body.consent:
        return JSONResponse(
            {"ok": False,
             "error": "file download needs your consent: confirm the URL "
                      "and the file name first"},
            status_code=400,
        )
    url = (body.url or "").strip()
    if not url.startswith(("http://", "https://")):
        return JSONResponse(
            {"ok": False, "error": "url must start with http:// or https://"},
            status_code=400,
        )
    filename = (body.filename or "").strip()
    if not _FILENAME.match(filename) or ".." in filename:
        return JSONResponse(
            {"ok": False,
             "error": f"bad file name {filename!r}: use a plain file name, "
                      "no folders, no '..'"},
            status_code=400,
        )
    sha256 = (body.sha256 or "").strip().lower() or None
    if sha256 and (len(sha256) != 64
                   or any(c not in "0123456789abcdef" for c in sha256)):
        return JSONResponse(
            {"ok": False, "error": "sha256 must be 64 hex characters"},
            status_code=400,
        )
    db = _db(request)
    settings = _settings(request)
    dest = Path(settings.data_dir) / "models" / filename
    record_download(db, filename, "file", "downloading", source_url=url)
    progress = {"completed": 0, "total": 0}

    def _on_progress(p: dict) -> None:
        progress.update(p)
        record_download(db, filename, "file", "downloading",
                        source_url=url,
                        bytes_completed=p["completed"],
                        bytes_total=p["total"])

    try:
        result = download_file_resumable(
            url, dest, expected_sha256=sha256, on_progress=_on_progress)
    except DownloadError as e:
        record_download(db, filename, "file", "failed", source_url=url,
                        bytes_completed=progress["completed"],
                        bytes_total=progress["total"])
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)
    record_download(db, filename, "file", "completed", source_url=url,
                    bytes_completed=result["bytes"],
                    bytes_total=result["bytes"])
    # Lane H (spec 6): a finished file download is a long job — one
    # toast, OS-eligible when Dot is backgrounded.
    with contextlib.suppress(sqlite3.Error):
        from .notifications import notify

        notify(db, "download", f"{filename} downloaded",
               f"Saved to the models folder ({result['bytes']} bytes).",
               os_eligible=True, long_task=True,
               job_key=f"file:{filename}", job_state="done")
    result["download"] = get_download(db, filename)
    return result
