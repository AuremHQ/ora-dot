"""Phase 2 — data deewar (user wall). NEW module, no existing file touched.

Hard rule: the owner's personal data NEVER leaves the owner scope, and no
user ever sees another user's data. This module is the server-side wall
every data path must pass through once Phase 0/1 (users + auth) lands:

1. Every user-scoped table query carries ``user_id = ?`` — enforced here,
   not left to each call site. An UNREGISTERED table is refused (fail
   closed), so a new table cannot silently leak.
2. Per-user folders: ``data/users/<user_id>/`` — a user is confined to
   their own folder; ``..``, absolute paths, ``~`` and symlink escapes
   are refused.
3. Search index rows carry ``user_id`` and every search filters on it
   BEFORE matching content.
4. Background jobs / triggers carry the creator's ``user_id`` context.
   A job payload can never grant owner rights: reserved keys are
   stripped at enqueue, and an owner-role job only keeps owner rights
   with a valid server HMAC signature (see ``make_job``).
5. Migration to add ``user_id`` is code-safe only: backup first, row
   counts before/after must match, existing rows backfill to the owner
   (pre-multi-user data IS the owner's), any failure rolls back. This
   module never touches real PC data on its own — callers pass the
   connection/path explicitly.
6. Another user's resource is indistinguishable from a missing one:
   same 404, no existence leak. The attempt is audited as
   ``cross-user-attempt`` WITHOUT any content/secret values.

Identity comes from the server (Phase 0/1 auth), never from client or
model payloads. Colours/UI are untouched by this lane.
"""

from __future__ import annotations

import gc
import hashlib
import hmac
import re
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# ---------------------------------------------------------------- identity

_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

ROLES = ("owner", "user")


def validate_user_id(user_id: Any) -> str:
    """A user_id is a plain token — never a path. ``../owner`` dies here."""
    if not isinstance(user_id, str) or not _USER_ID_RE.match(user_id):
        raise ValueError(f"invalid user_id: {user_id!r}")
    return user_id


@dataclass(frozen=True)
class UserContext:
    """Server-issued identity for one request/job. Frozen on purpose."""

    user_id: str
    role: str = "user"

    def __post_init__(self) -> None:
        validate_user_id(self.user_id)
        if self.role not in ROLES:
            raise ValueError(f"invalid role: {self.role!r}")

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"


class ResourceNotFound(Exception):
    """404 for missing AND for other-user resources — identical outside."""

    status_code = 404

    def __init__(self, message: str = "not found") -> None:
        super().__init__(message)


class WallViolation(Exception):
    """A query/path/job tried to step outside the wall. Refused, audited."""

    status_code = 404


# ------------------------------------------------------------------- audit

AuditSink = Callable[[dict], None]


def emit_audit(sink: Optional[AuditSink | list], event: dict) -> None:
    """Audit carries ids/kinds only — never content, paths or secrets."""
    safe = {
        "event": str(event.get("event", "cross-user-attempt")),
        "actor_user_id": event.get("actor_user_id"),
        "resource_kind": event.get("resource_kind"),
        "tool": event.get("tool"),
        "status": event.get("status", 404),
        "ts": event.get("ts", time.time()),
    }
    if sink is None:
        return
    if isinstance(sink, list):
        sink.append(safe)
    else:
        sink(safe)


def audit_cross_user(sink, ctx: UserContext, resource_kind: str,
                     tool: Optional[str] = None) -> None:
    emit_audit(sink, {
        "event": "cross-user-attempt",
        "actor_user_id": ctx.user_id,
        "resource_kind": resource_kind,
        "tool": tool,
        "status": 404,
    })


# ------------------------------------------------------- table query filter

#: Every table that holds per-user data MUST be registered here. Phase 0/1
#: integration: register each real table; anything unregistered is refused.
USER_SCOPED_TABLES = frozenset({
    "conversations", "messages", "memory_items", "documents", "notes",
    "audit_events", "runs", "goals", "goal_steps", "reminders",
    "triggers", "scheduler_jobs", "background_jobs", "cards", "projects",
    "bots", "profile", "search_index", "usage_quota", "notifications",
    "watched_folders", "chat_history", "turn_memory", "house_rules",
    "playbooks", "skills_installed", "media_items", "downloads",
    "customer_records", "invoices", "sessions", "devices",
    "mu_notes",  # multi-user wiring: /api/me notes (user_id pinned)
})

_FORBIDDEN_WHERE = re.compile(
    r"(;|--|/\*|\bor\b|\bunion\b|\buser_id\b)", re.IGNORECASE)


def _check_table(table: str) -> str:
    if table not in USER_SCOPED_TABLES:
        raise WallViolation(f"unregistered user-scoped table: {table!r}")
    return table


def _check_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise WallViolation(f"invalid identifier: {name!r}")
    return name


def build_scoped_select(table: str, ctx: UserContext,
                        columns: str = "*",
                        extra_where: str = "",
                        extra_params: Iterable[Any] = (),
                        order_by: str = "") -> tuple[str, tuple]:
    """SELECT that ALWAYS starts ``WHERE user_id = ?``.

    ``extra_where`` may narrow further but can never mention ``user_id``,
    ``OR``, ``UNION`` or comment/statement tricks — those would widen the
    wall. Values always travel as bound parameters.
    """
    _check_table(table)
    if columns != "*":
        cols = [c.strip() for c in columns.split(",")]
        columns = ", ".join(_check_ident(c) for c in cols)
    if extra_where and _FORBIDDEN_WHERE.search(extra_where):
        raise WallViolation("extra_where may not widen user scope")
    sql = f"SELECT {columns} FROM {table} WHERE user_id = ?"
    params: list[Any] = [ctx.user_id]
    if extra_where:
        sql += f" AND ({extra_where})"
        params.extend(extra_params)
    if order_by:
        parts = order_by.split()
        col = _check_ident(parts[0])
        direction = "DESC" if len(parts) > 1 and parts[1].upper() == "DESC" else "ASC"
        sql += f" ORDER BY {col} {direction}"
    return sql, tuple(params)


class ScopedStore:
    """sqlite access where every operation is pinned to ``ctx.user_id``.

    Tables need ``id`` + ``user_id`` columns (see migration below).
    Cross-user get/update/delete raises the same 404 as a missing row
    and writes a ``cross-user-attempt`` audit event.
    """

    def __init__(self, conn: sqlite3.Connection,
                 audit_sink: Optional[AuditSink | list] = None) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.audit_sink = audit_sink

    def insert(self, table: str, ctx: UserContext, row: dict) -> int:
        _check_table(table)
        row = dict(row)
        claimed = row.pop("user_id", None)
        if claimed is not None and claimed != ctx.user_id:
            audit_cross_user(self.audit_sink, ctx, table)
            raise ResourceNotFound()
        row["user_id"] = ctx.user_id
        cols = [_check_ident(c) for c in row]
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) "
               f"VALUES ({', '.join('?' for _ in cols)})")
        cur = self.conn.execute(sql, [row[c] for c in cols])
        self.conn.commit()
        return int(cur.lastrowid)

    def _exists_for_other(self, table: str, ctx: UserContext, row_id: Any) -> bool:
        cur = self.conn.execute(
            f"SELECT 1 FROM {table} WHERE id = ? AND user_id != ? LIMIT 1",
            (row_id, ctx.user_id))
        return cur.fetchone() is not None

    def get(self, table: str, ctx: UserContext, row_id: Any) -> dict:
        _check_table(table)
        cur = self.conn.execute(
            f"SELECT * FROM {table} WHERE id = ? AND user_id = ?",
            (row_id, ctx.user_id))
        found = cur.fetchone()
        if found is None:
            if self._exists_for_other(table, ctx, row_id):
                audit_cross_user(self.audit_sink, ctx, table)
            raise ResourceNotFound()
        return dict(found)

    def list(self, table: str, ctx: UserContext,
             extra_where: str = "", extra_params: Iterable[Any] = (),
             order_by: str = "") -> list[dict]:
        sql, params = build_scoped_select(
            table, ctx, extra_where=extra_where,
            extra_params=extra_params, order_by=order_by)
        return [dict(r) for r in self.conn.execute(sql, params)]

    def update(self, table: str, ctx: UserContext, row_id: Any,
               changes: dict) -> dict:
        _check_table(table)
        changes = dict(changes)
        changes.pop("id", None)
        claimed = changes.pop("user_id", None)
        if claimed is not None and claimed != ctx.user_id:
            audit_cross_user(self.audit_sink, ctx, table)
            raise ResourceNotFound()
        if not changes:
            return self.get(table, ctx, row_id)
        cols = [_check_ident(c) for c in changes]
        sql = (f"UPDATE {table} SET {', '.join(c + ' = ?' for c in cols)} "
               f"WHERE id = ? AND user_id = ?")
        cur = self.conn.execute(sql, [changes[c] for c in cols]
                                + [row_id, ctx.user_id])
        self.conn.commit()
        if cur.rowcount == 0:
            if self._exists_for_other(table, ctx, row_id):
                audit_cross_user(self.audit_sink, ctx, table)
            raise ResourceNotFound()
        return self.get(table, ctx, row_id)

    def delete(self, table: str, ctx: UserContext, row_id: Any) -> None:
        _check_table(table)
        cur = self.conn.execute(
            f"DELETE FROM {table} WHERE id = ? AND user_id = ?",
            (row_id, ctx.user_id))
        self.conn.commit()
        if cur.rowcount == 0:
            if self._exists_for_other(table, ctx, row_id):
                audit_cross_user(self.audit_sink, ctx, table)
            raise ResourceNotFound()


# ------------------------------------------------------------- user folders

def user_data_dir(base_dir: str | Path, ctx: UserContext) -> Path:
    """``<base>/data/users/<user_id>/`` — the only folder a user owns."""
    return Path(base_dir) / "data" / "users" / validate_user_id(ctx.user_id)


def resolve_user_path(base_dir: str | Path, ctx: UserContext,
                      relative: str | Path,
                      audit_sink: Optional[AuditSink | list] = None) -> Path:
    """Allow-list path resolution inside the user's own folder.

    Refuses (404 + audit): absolute paths, ``..`` anywhere, ``~``, drive
    letters, NUL, and symlink escapes. Owner is confined to the owner
    folder too — nobody resolves into someone else's folder, ever.
    """
    raw = str(relative)
    root = user_data_dir(base_dir, ctx)

    def refuse() -> Path:
        audit_cross_user(audit_sink, ctx, "file")
        raise ResourceNotFound()

    if (not raw or "\x00" in raw or raw.startswith("~")
            or Path(raw).is_absolute()
            or re.match(r"^[A-Za-z]:", raw)
            or ".." in Path(raw).parts):
        return refuse()
    candidate = (root / raw).resolve()
    if candidate != root.resolve() and root.resolve() not in candidate.parents:
        return refuse()
    return candidate


# -------------------------------------------------------------- search index

class UserSearchIndex:
    """Search rows carry user_id; search filters user_id BEFORE content."""

    def __init__(self, conn: sqlite3.Connection,
                 audit_sink: Optional[AuditSink | list] = None) -> None:
        self.conn = conn
        self.audit_sink = audit_sink
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS search_index ("
            " user_id TEXT NOT NULL, doc_id TEXT NOT NULL, body TEXT NOT NULL,"
            " PRIMARY KEY (user_id, doc_id))")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_index_user "
            "ON search_index(user_id)")
        self.conn.commit()

    def index_doc(self, ctx: UserContext, doc_id: str, body: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO search_index (user_id, doc_id, body) "
            "VALUES (?, ?, ?)", (ctx.user_id, str(doc_id), body))
        self.conn.commit()

    def search(self, ctx: UserContext, query: str) -> list[dict]:
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%") \
                           .replace("_", "\\_") + "%"
        cur = self.conn.execute(
            "SELECT doc_id, body FROM search_index "
            "WHERE user_id = ? AND body LIKE ? ESCAPE '\\' ORDER BY doc_id",
            (ctx.user_id, like))
        return [{"doc_id": r[0], "body": r[1]} for r in cur]

    def get_doc(self, ctx: UserContext, doc_id: str) -> dict:
        cur = self.conn.execute(
            "SELECT doc_id, body FROM search_index "
            "WHERE user_id = ? AND doc_id = ?", (ctx.user_id, str(doc_id)))
        found = cur.fetchone()
        if found is None:
            other = self.conn.execute(
                "SELECT 1 FROM search_index WHERE doc_id = ? AND user_id != ?",
                (str(doc_id), ctx.user_id)).fetchone()
            if other:
                audit_cross_user(self.audit_sink, ctx, "search_index")
            raise ResourceNotFound()
        return {"doc_id": found[0], "body": found[1]}


# ------------------------------------------------- background jobs / triggers

_RESERVED_PAYLOAD_KEYS = {"user_id", "role", "is_owner", "owner", "actor"}


@dataclass
class BackgroundJob:
    job_id: str
    kind: str
    user_id: str
    role: str = "user"
    payload: dict = field(default_factory=dict)
    signature: str = ""


def _sign(job: BackgroundJob, signing_key: bytes) -> str:
    msg = f"{job.job_id}|{job.kind}|{job.user_id}|{job.role}".encode()
    return hmac.new(signing_key, msg, hashlib.sha256).hexdigest()


def make_job(ctx: UserContext, kind: str, payload: Optional[dict] = None,
             signing_key: Optional[bytes] = None) -> BackgroundJob:
    """Enqueue-time context capture. Payload identity claims are stripped;
    only the server-issued ``ctx`` decides who the job runs as."""
    clean = {k: v for k, v in (payload or {}).items()
             if k not in _RESERVED_PAYLOAD_KEYS}
    job = BackgroundJob(job_id=uuid.uuid4().hex, kind=str(kind),
                        user_id=ctx.user_id, role=ctx.role, payload=clean)
    if signing_key:
        job.signature = _sign(job, signing_key)
    return job


def make_trigger(ctx: UserContext, kind: str, payload: Optional[dict] = None,
                 signing_key: Optional[bytes] = None) -> BackgroundJob:
    """A trigger is a job: creator's user_id, never the scheduler's rights."""
    return make_job(ctx, f"trigger:{kind}", payload, signing_key)


def job_context(job: BackgroundJob,
                signing_key: Optional[bytes] = None,
                audit_sink: Optional[AuditSink | list] = None) -> UserContext:
    """Effective context at run time.

    Owner rights survive ONLY for a job the server signed as owner.
    A user job, a forged owner claim, or an unsigned owner job all run
    as plain ``user`` pinned to ``job.user_id`` — the background process
    running as the owner grants nothing.
    """
    validate_user_id(job.user_id)
    role = "user"
    if job.role == "owner":
        if (signing_key and job.signature
                and hmac.compare_digest(job.signature, _sign(job, signing_key))):
            role = "owner"
        else:
            emit_audit(audit_sink, {
                "event": "cross-user-attempt",
                "actor_user_id": job.user_id,
                "resource_kind": "background_job_owner_claim",
                "status": 404,
            })
    return UserContext(user_id=job.user_id, role=role)


def run_background_job(job: BackgroundJob, handler: Callable,
                       signing_key: Optional[bytes] = None,
                       audit_sink: Optional[AuditSink | list] = None):
    ctx = job_context(job, signing_key=signing_key, audit_sink=audit_sink)
    return handler(ctx, job.payload)


# ---------------------------------------------------------------- migration

class MigrationError(Exception):
    pass


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def row_counts(conn: sqlite3.Connection, tables: Iterable[str]) -> dict:
    existing = _table_names(conn)
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in tables if t in existing}


def backup_database(conn: sqlite3.Connection, backup_path: str | Path) -> Path:
    """SQLite online backup to a NEW file — never overwrites a backup."""
    dest = Path(backup_path)
    if dest.exists():
        raise MigrationError(f"backup already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(dest))
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


def migrate_add_user_id(conn: sqlite3.Connection, tables: Iterable[str],
                        owner_user_id: str, backup_path: str | Path) -> dict:
    """Add ``user_id`` to each existing table, safely.

    Order: backup -> row counts -> one transaction (add column, backfill
    existing rows to the OWNER — pre-multi-user data is the owner's —
    index) -> row counts again, must match exactly. Any failure rolls
    the transaction back; the backup file stays for manual restore.
    Idempotent: tables already carrying ``user_id`` are left as-is
    (NULLs still backfilled to owner). Callers pass the connection —
    this never opens real PC data by itself.
    """
    validate_user_id(owner_user_id)
    tables = [_check_ident(t) for t in tables]
    backup = backup_database(conn, backup_path)
    before = row_counts(conn, tables)
    migrated, skipped = [], []
    try:
        conn.execute("BEGIN")
        existing = _table_names(conn)
        for table in tables:
            if table not in existing:
                skipped.append(table)
                continue
            if "user_id" not in _columns(conn, table):
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN user_id TEXT")
            conn.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL",
                (owner_user_id,))
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_user_id "
                f"ON {table}(user_id)")
            migrated.append(table)
        after = row_counts(conn, tables)
        if after != before:
            raise MigrationError(
                f"row count mismatch: before={before} after={after}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"backup": str(backup), "row_counts_before": before,
            "row_counts_after": after, "migrated": migrated,
            "skipped_missing": skipped, "owner_user_id": owner_user_id}


def merge_mu_notes_into_notes(conn: sqlite3.Connection,
                              backup_path: str | Path) -> dict:
    """G2 note (mu_notes orphan band): Phase 2 migration ke baad member
    notes mu_notes se real notes table me user_id ke saath merge.

    Shartein: notes par user_id pehle se ho (migrate_add_user_id chala
    ho) warna MigrationError — aadha merge kabhi nahi. Backup pehle,
    ek transaction, marker table se idempotent (dobara chalane par
    duplicate nahi), row-count verify: notes badhe = merged rows.
    mu_notes rows delete NAHI hote (rollback ke liye bache rehte hain);
    unhe hatana alag GO ka kaam hai."""
    existing = _table_names(conn)
    if "mu_notes" not in existing:
        return {"merged": 0, "skipped": "there is no mu_notes table"}
    if "notes" not in existing or "user_id" not in _columns(conn, "notes"):
        raise MigrationError(
            "notes.user_id does not exist — run migrate_add_user_id first")
    backup = backup_database(conn, backup_path)
    before = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    try:
        conn.execute("BEGIN")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mu_notes_merged ("
            " mu_id INTEGER PRIMARY KEY, notes_id INTEGER NOT NULL)")
        rows = conn.execute(
            "SELECT id, user_id, title, body, created_at FROM mu_notes"
            " WHERE id NOT IN (SELECT mu_id FROM mu_notes_merged)"
            " ORDER BY id").fetchall()
        for mu_id, user_id, title, body, created_at in rows:
            validate_user_id(str(user_id))
            cur = conn.execute(
                "INSERT INTO notes (title, body, tags, created_at,"
                " updated_at, user_id) VALUES (?,?,?,?,?,?)",
                (title or "Untitled", body or "", "", created_at,
                 created_at, str(user_id)))
            conn.execute("INSERT INTO mu_notes_merged VALUES (?,?)",
                         (mu_id, cur.lastrowid))
        after = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        if after != before + len(rows):
            raise MigrationError(
                f"row count mismatch: before={before} after={after}"
                f" merged={len(rows)}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"backup": str(backup), "merged": len(rows),
            "notes_before": before, "notes_after": after}


def restore_from_backup(db_path: str | Path, backup_path: str | Path) -> None:
    """Rollback for a file database: replace it with the backup copy."""
    db, backup = Path(db_path), Path(backup_path)
    if db.resolve() == backup.resolve():
        raise MigrationError("backup and database are the same file")
    if not backup.exists():
        raise MigrationError(f"backup missing: {backup}")
    # Windows par band hue sqlite connection ka file lock kuch
    # pal der se chhootta hai (WinError 32, PC suite me baar-baar
    # pakda 2026-12-16) — copy/unlink dono retry ke saath, warna
    # asal G2 rollback aadhe me ruk sakta hai.
    def _retry(fn):
        # Khule reh gaye sqlite connection objects (caller ke) WAL
        # lock pakde rehte hain — gc unhe band kar deta hai agar
        # wo unreachable hain. Asal rollback me Dot band hota hai,
        # ye sirf lock chhootne ka intezaar hai, bypass nahi.
        gc.collect()
        last = None
        for _ in range(50):
            try:
                return fn()
            except PermissionError as exc:
                last = exc
                time.sleep(0.2)
        raise last

    _retry(lambda: shutil.copyfile(backup, db))
    # WAL sidecars purani (migrated) haalat ke hain — unhe chhod diya
    # to sqlite restore ki hui file par WAL replay karke migration
    # wapas le aata hai (leak-proof suite me pakda gaya). Dot band
    # haalat me hi rollback chalta hai, isliye sidecar hatana safe hai.
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        try:
            _retry(sidecar.unlink)
        except FileNotFoundError:
            pass
