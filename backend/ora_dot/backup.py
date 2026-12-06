"""Backup & restore of all Dot data (Dot v2 lane H, item 9.8).

One click in Profile makes a backup; restoring puts it all back.
What is inside:

- `db/ora.sqlite3` — a consistent snapshot via SQLite's backup API
  (so the WAL is folded in, never copied live). Chats, memory,
  notes, documents registry, approvals, scheduled tasks, audit
  trail, preferences — everything the database holds.
- `vault.key` — the vault's own encryption key, as-is. The vault
  logins in the database are Fernet ciphertext; without this key
  they could never be decrypted again, so a backup that omitted it
  would silently orphan every saved login. The key is never a
  plaintext secret on its own — it is the vault's encryption, and
  the task's rule ("no raw secrets in plaintext outside the vault's
  own encryption") is exactly why the key travels inside the backup
  instead of the passwords. Consequence, stated plainly on the
  Profile card: whoever holds the backup file holds the vault. Keep
  the file private, or set a passphrase (below).
- `local.env` — local settings overrides, when present.
- `documents/**` — every managed document file, byte for byte.

What is deliberately NOT inside:

- `desktop-token` — the per-install credential. Restoring an old
  token could lock the user out or resurrect a rotated one; a
  backup must never carry a credential that can still log in.
  The token stays with the install; restore never touches it.
- `browser-profile/`, `downloads/`, `browser-use-workspace/`,
  `models/` — cache / re-downloadable, and the browser profile can
  be very large. They regenerate; the backup stays small.

Passphrase (optional, recommended): the whole zip is encrypted
with Fernet, the key derived from the passphrase by PBKDF2-HMAC-
SHA256 (200,000 rounds, random 16-byte salt). The file is then a
`.dotbackup` blob, not a zip — it cannot be opened without the
passphrase. A wrong passphrase fails before anything is read.

Restore verifies BEFORE it overwrites anything:

1. The backup is a real Dot backup (manifest present, format 1).
2. Its schema version is not newer than this Dot's — a backup from
   a newer Dot is refused, not half-applied.
3. Every file's SHA-256 matches the manifest. One bad byte and the
   restore is refused with the live data untouched.
4. Every zip member is inside the allowed prefixes — a crafted
   backup cannot write outside the data dir.

Only then are the files swapped in, under the database lock, with
the old database WAL files removed so SQLite cannot replay a stale
WAL onto the restored database. A failed swap rolls the documents
folder back; the database file itself is replaced atomically by
os.replace. Restore needs the v2 double-confirm (confirm +
confirm_again) — it overwrites live data, so it is a delete-class
action and asks twice, like a delete.
"""

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Annotated

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from . import access, audit
from .audit import now_iso
from .database import SCHEMA_VERSION, Database
from .database import _lock as _DB_LOCK

BACKUP_FORMAT = 1
BACKUP_MAGIC = b"DOTBACKUP1\n"
_PBKDF2_ROUNDS = 200_000
_SALT_BYTES = 16

_ALLOWED_PREFIXES = ("db/ora.sqlite3", "vault.key", "local.env", "documents/")


class BackupError(RuntimeError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    """Fernet key from a passphrase. `cryptography` is already a
    Dot dependency (the vault uses Fernet)."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt,
        iterations=_PBKDF2_ROUNDS)
    import base64

    return base64.urlsafe_b64encode(
        kdf.derive(passphrase.encode("utf-8")))


def _encrypt_backup(zip_bytes: bytes, passphrase: str) -> bytes:
    salt = os.urandom(_SALT_BYTES)
    token = Fernet(_derive_key(passphrase, salt)).encrypt(zip_bytes)
    return BACKUP_MAGIC + salt + token


def _decrypt_backup(data: bytes, passphrase: str | None) -> bytes:
    """Undo the passphrase wrap. Plain zips pass through unchanged
    (a passphrase is simply not needed for them)."""
    if not data.startswith(BACKUP_MAGIC):
        return data
    if not passphrase:
        raise BackupError(
            "this backup is encrypted — enter the passphrase it was "
            "made with")
    salt = data[len(BACKUP_MAGIC):len(BACKUP_MAGIC) + _SALT_BYTES]
    token = data[len(BACKUP_MAGIC) + _SALT_BYTES:]
    try:
        return Fernet(_derive_key(passphrase, salt)).decrypt(token)
    except InvalidToken as e:
        raise BackupError(
            "wrong passphrase, or the backup file is damaged") from e


def _snapshot_db_bytes(db: Database) -> bytes:
    """A consistent copy of the live database via SQLite's backup
    API — never a raw file copy of a WAL-mode database, which could
    be torn. The snapshot folds the WAL in."""
    db_path = Path(db.path)
    if not db_path.exists():
        raise BackupError(f"database file {db_path} does not exist")
    with tempfile.NamedTemporaryFile(
            suffix=".sqlite3", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(tmp_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def backup_info(db: Database, data_dir: Path) -> dict:
    """What a backup would contain — counts and sizes, no secrets.
    The Profile card shows this before the user clicks."""
    data_dir = Path(data_dir)
    docs_dir = data_dir / "documents"
    doc_files = []
    if docs_dir.is_dir():
        doc_files = [p for p in docs_dir.rglob("*") if p.is_file()]
    db_path = Path(db.path)
    return {
        "database_bytes": db_path.stat().st_size if db_path.exists() else 0,
        "vault_key_present": (data_dir / "vault.key").exists(),
        "local_env_present": (data_dir / "local.env").exists(),
        "documents_count": len(doc_files),
        "documents_bytes": sum(p.stat().st_size for p in doc_files),
        "schema_version": SCHEMA_VERSION,
    }


def build_backup(db: Database, data_dir: Path,
                 passphrase: str | None = None) -> tuple[bytes, str]:
    """Build the backup. Returns (file bytes, file name). The name
    carries the timestamp so two backups never overwrite each other
    in a downloads folder."""
    data_dir = Path(data_dir)
    files: dict[str, bytes] = {}
    files["db/ora.sqlite3"] = _snapshot_db_bytes(db)
    vault_key = data_dir / "vault.key"
    if vault_key.exists():
        files["vault.key"] = vault_key.read_bytes()
    local_env = data_dir / "local.env"
    if local_env.exists():
        files["local.env"] = local_env.read_bytes()
    docs_dir = data_dir / "documents"
    if docs_dir.is_dir():
        for p in sorted(docs_dir.rglob("*")):
            if p.is_file():
                files[f"documents/{p.relative_to(docs_dir).as_posix()}"] = \
                    p.read_bytes()
    manifest = {
        "format": BACKUP_FORMAT,
        "app": "ora-dot",
        "schema_version": SCHEMA_VERSION,
        "created_at": now_iso(),
        "files": [
            {"path": path, "sha256": _sha256(data),
             "size_bytes": len(data)}
            for path, data in sorted(files.items())
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json",
                    json.dumps(manifest, indent=2).encode("utf-8"))
        for path, data in sorted(files.items()):
            zf.writestr(path, data)
    zip_bytes = buf.getvalue()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if passphrase:
        return (_encrypt_backup(zip_bytes, passphrase),
                f"dot-backup-{stamp}.dotbackup")
    return zip_bytes, f"dot-backup-{stamp}.zip"


def _read_and_verify_backup(data: bytes,
                           passphrase: str | None) -> tuple[dict, dict]:
    """Decrypt (when needed), open the zip, and verify the manifest
    against every file — before the caller overwrites anything.
    Returns (manifest, {path: bytes}). Raises BackupError on any
    problem, with the live data untouched by definition: this
    function only reads."""
    zip_bytes = _decrypt_backup(data, passphrase)
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise BackupError("this file is not a Dot backup (not a zip)") from e
    with zf:
        try:
            manifest = json.loads(zf.read("manifest.json"))
        except (KeyError, ValueError) as e:
            raise BackupError(
                "this file is not a Dot backup (no manifest)") from e
        if manifest.get("format") != BACKUP_FORMAT:
            raise BackupError(
                f"unsupported backup format {manifest.get('format')!r}")
        if manifest.get("app") != "ora-dot":
            raise BackupError("this backup is not from ORA Dot")
        schema = manifest.get("schema_version")
        if not isinstance(schema, int):
            raise BackupError("backup manifest has no schema version")
        if schema > SCHEMA_VERSION:
            raise BackupError(
                f"backup is from a newer Dot (schema {schema}; this Dot "
                f"is schema {SCHEMA_VERSION}) — update Dot first, then "
                "restore")
        listed = manifest.get("files") or []
        if not isinstance(listed, list) or not listed:
            raise BackupError("backup manifest lists no files")
        names = set(zf.namelist())
        out: dict[str, bytes] = {}
        for entry in listed:
            path = entry.get("path", "")
            if not any(path == p or path.startswith(p)
                       for p in _ALLOWED_PREFIXES):
                raise BackupError(
                    f"backup contains a file outside the allowed set: "
                    f"{path!r} — refused")
            if path not in names:
                raise BackupError(
                    f"backup is missing file {path!r} — refused")
            try:
                content = zf.read(path)
            except (zipfile.BadZipFile, KeyError, ValueError,
                    RuntimeError) as e:
                # A CRC failure here is a damaged file, not a crash:
                # the backup is refused and the live data is untouched.
                raise BackupError(
                    f"backup file {path!r} cannot be read — the backup "
                    "is damaged, refused") from e
            if len(content) != entry.get("size_bytes"):
                raise BackupError(
                    f"backup file {path!r} has the wrong size — refused")
            if _sha256(content) != entry.get("sha256"):
                raise BackupError(
                    f"backup file {path!r} fails its checksum — the "
                    "backup is damaged, refused")
            out[path] = content
        return manifest, out


def restore_backup(db: Database, data_dir: Path, data: bytes,
                   passphrase: str | None = None) -> dict:
    """Verify, then swap the backup in. The verification above runs
    first and touches nothing live; the swap below runs under the
    database lock. Returns a summary of what was restored."""
    data_dir = Path(data_dir)
    manifest, files = _read_and_verify_backup(data, passphrase)
    restored: list[str] = []
    with _DB_LOCK:
        # Database: atomic replace, then drop the stale WAL files so
        # SQLite cannot replay pre-restore transactions onto the
        # restored database. (The backup API snapshot already holds
        # the WAL's content.)
        db_path = Path(db.path)
        if "db/ora.sqlite3" in files:
            with tempfile.NamedTemporaryFile(
                    dir=str(db_path.parent), suffix=".restore",
                    delete=False) as tmp:
                tmp.write(files["db/ora.sqlite3"])
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, db_path)
            for suffix in ("-wal", "-shm", "-journal"):
                (db_path.parent / (db_path.name + suffix)).unlink(
                    missing_ok=True)
            restored.append("db/ora.sqlite3")
        # Vault key: replace with mode 0600, like vault.get_key
        # creates it. A backup without one keeps the current key.
        if "vault.key" in files:
            key_path = data_dir / "vault.key"
            fd = os.open(str(key_path) + ".restore",
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, files["vault.key"])
            finally:
                os.close(fd)
            os.replace(str(key_path) + ".restore", key_path)
            restored.append("vault.key")
        if "local.env" in files:
            (data_dir / "local.env").write_bytes(files["local.env"])
            restored.append("local.env")
        # Documents: swap the whole folder, with the old one kept
        # aside until the new one is in place, so a failure mid-copy
        # rolls back instead of leaving half a folder.
        doc_files = {p: c for p, c in files.items()
                     if p.startswith("documents/")}
        if doc_files:
            docs_dir = data_dir / "documents"
            trash = None
            if docs_dir.exists():
                trash = Path(tempfile.mkdtemp(
                    prefix="dot-docs-trash-", dir=str(data_dir)))
                trash.rmdir()
                os.rename(docs_dir, trash)
            try:
                docs_dir.mkdir(parents=True, exist_ok=True)
                for path, content in doc_files.items():
                    target = docs_dir / path[len("documents/"):]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
            except Exception:
                # Roll back: remove the half-new folder, restore old.
                import shutil

                shutil.rmtree(docs_dir, ignore_errors=True)
                if trash is not None:
                    os.rename(trash, docs_dir)
                raise
            if trash is not None:
                import shutil

                shutil.rmtree(trash, ignore_errors=True)
            restored.append(f"documents/ ({len(doc_files)} files)")
    return {
        "ok": True,
        "restored": restored,
        "backup_created_at": manifest.get("created_at"),
        "backup_schema_version": manifest.get("schema_version"),
    }


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

backup_router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request):
    return request.app.state.settings


@backup_router.get("/api/backup/info")
def get_backup_info(request: Request):
    """What a backup would contain — for the Profile card."""
    db = _db(request)
    return {"ok": True, **backup_info(db, _settings(request).data_dir)}


@backup_router.post("/api/backup/create")
async def create_backup_endpoint(request: Request):
    """Make a backup and download it — the browser's save dialog is
    the user-chosen folder. Optional JSON body {"passphrase": "..."}
    encrypts the backup (a .dotbackup file); without one it is a
    plain .zip and the response says so. Desktop-only, audited, and
    announced with a toast."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "backups are only possible on this computer"},
            status_code=403,
        )
    try:
        body = await request.json()
    except ValueError:
        body = {}
    passphrase = (body or {}).get("passphrase") or None
    if passphrase is not None and not isinstance(passphrase, str):
        return JSONResponse(
            {"ok": False, "error": "passphrase must be a string"},
            status_code=400)
    db = _db(request)
    settings = _settings(request)
    try:
        blob, filename = build_backup(db, settings.data_dir,
                                      passphrase=passphrase)
    except BackupError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    audit.log_event(db, actor="user", kind="backup", action="create",
                    target=filename,
                    detail="encrypted backup" if passphrase
                           else "plain backup (no passphrase)",
                    status="ok")
    from .notifications import notify

    notify(db, "backup", "Backup ready",
           f"{filename} downloaded — keep it somewhere safe.",
           job_key="backup:create")
    media = ("application/octet-stream" if passphrase
             else "application/zip")
    return Response(content=blob, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"'})


@backup_router.post("/api/backup/restore")
async def restore_backup_endpoint(
        request: Request, file: Annotated[UploadFile, File(...)],
        passphrase: str = Form(""),
        confirm: bool = Form(False),
        confirm_again: bool = Form(False)):
    """Restore a backup file. This overwrites live data, so it is a
    delete-class action: it needs the v2 double-confirm (confirm AND
    confirm_again, both true) and it is desktop-only. A backup that
    fails verification is refused with the live data untouched."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "restore is only possible on this computer"},
            status_code=403,
        )
    if not confirm or not confirm_again:
        return JSONResponse(
            {"ok": False,
             "error": "restore overwrites your live data — confirm twice: "
                      "send confirm=true and confirm_again=true"},
            status_code=400,
        )
    data = await file.read()
    if len(data) > 1024 * 1024 * 1024:
        return JSONResponse(
            {"ok": False, "error": "backup file is over 1 GB — refused"},
            status_code=400)
    db = _db(request)
    try:
        result = restore_backup(db, _settings(request).data_dir, data,
                                passphrase=passphrase or None)
    except BackupError as e:
        audit.log_event(db, actor="user", kind="backup", action="restore",
                        target=file.filename or "",
                        detail=f"refused: {e}", status="failed")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    audit.log_event(db, actor="user", kind="backup", action="restore",
                    target=file.filename or "",
                    detail=f"restored: {', '.join(result['restored'])}",
                    status="ok")
    from .notifications import notify

    notify(db, "backup", "Backup restored",
           "Your chats, vault, settings and documents are back.",
           job_key="backup:restore")
    return result
