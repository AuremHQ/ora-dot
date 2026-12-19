"""Multi-user v2 wiring — Phase 0+1+2/3+4/5 ek running app me.

Duplicate-system decisions (ek hi sach, baaki adapt):
- Identity / invite / login / session = auth_v2 ONLY. Invite 24h
  (roadmap), admin45 ka 72h invite aur uska reference user store
  wired NAHI hai — admin45 AdminService auth_v2 ke upar adapter
  (AuthV2AdminStore) se chalta hai. admin45 invite/reset token
  auth_v2 se bante hain, claim/confirm auth_v2 routes se hote hain.
- Quota = ek limiter: agent_double_lock.QuotaLimiter (100/day member,
  owner uncapped, sqlite persist). admin45 ka byte-quota reservation
  wired nahi; set_quota sirf meta record hai (report me gap likha hai).
- CSRF / Origin = Phase 0 foundation (od_csrf double-submit + Origin
  allowlist, access.py). admin45 router bhi wahi od_csrf cookie
  check karta hai (uska purana csrf_token naam badal diya).
- Rate limit login/invite = auth_v2 ka apna (5 fail = 15 min lock).
  Phase 0 ke generic buckets pairing claim par chalte rehte hain;
  dusra limiter login par nahi lagaya (duplicate hota).
- Roles: auth_v2 me owner/member hi hain. admin45 ka "admin" role
  wired app me exist nahi karta — admin invite/role-change refuse
  hota hai, admin router owner-only hai.

Member confinement access.py middleware me hai: member ko sirf
/auth/*, /api/me/*, POST /api/chat, GET /api/chat/runs/* milta hai;
baaki har /api/* = 404 (owner data ka existence bhi leak nahi).
Member chat temporary (non-persistent) force hota hai jab tak
conversations table par user_id migration nahi hota — warna member
ki chat owner ke conversations me ghus jaati.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .admin45.api import build_admin_router
from .admin45.interfaces import UserRecord
from .admin45.service import AdminError, AdminService
from .agent_double_lock import (
    REFUSAL_TEXT,
    QuotaExceeded,
    QuotaLimiter,
    ToolGate,
    detect_cross_user_request,
    visible_tools,
)
from .auth_v2 import AuthService
from .auth_v2.router import SESSION_COOKIE, make_router
from .user_wall import ResourceNotFound, ScopedStore, UserContext, UserSearchIndex

__all__ = [
    "install", "gate_chat_request", "gate_tool_request", "run_visible",
    "ctx_from_request", "visible_tools_for_request", "AuthV2AdminStore",
    "member_ctx_for_request", "member_prompt_items",
]

NOTES_TABLE = "mu_notes"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# ---------------------------------------------------------------- identity
def actor_of(request: Request) -> dict | None:
    """DB-verified user actor attached by access middleware, or None."""
    return getattr(request.state, "user", None)


def is_member(request: Request) -> bool:
    actor = actor_of(request)
    return actor is not None and actor.get("role") != "owner"


def ctx_from_request(request: Request) -> UserContext | None:
    actor = actor_of(request)
    if not actor:
        return None
    role = "owner" if actor.get("role") == "owner" else "user"
    return UserContext(str(actor["id"]), role)


def visible_tools_for_request(request: Request, all_tools) -> list[str]:
    """Lock 1 for the agent loop: member ko owner-only tools dikhte hi nahi.
    Desktop/device (owner ki apni machine) ko sab dikhta hai."""
    ctx = ctx_from_request(request)
    if ctx is None:
        return list(all_tools)
    return visible_tools(ctx, all_tools)


def member_ctx_for_request(request: Request) -> dict | None:
    """G1: agent ko jaane wala member scope. Owner/desktop/device =
    None (owner-scope turn pehle jaisa). Member = {user_id, role}
    jisse agent.py owner context sources band karta hai."""
    actor = actor_of(request)
    if actor is None or not is_member(request):
        return None
    return {"user_id": str(actor["id"]), "role": "user"}


def member_prompt_items(request: Request, limit: int = 10) -> list[dict]:
    """G1 prompt assembly ke liye member ke APNE items only (mu_notes,
    ScopedStore user_id pinned). Owner/dusre ka note yahan aa hi nahi
    sakta; agent side assemble_prompt dusri baar filter karta hai."""
    ctx = ctx_from_request(request)
    state = _state(request)
    if ctx is None or ctx.is_owner or state is None:
        return []
    with state["lock"]:
        notes = state["store"].list(NOTES_TABLE, ctx, order_by="id")
    items = []
    for note in notes[-limit:]:
        text = f"{note.get('title', '')}\n{note.get('body', '')}".strip()
        if text:
            items.append({"user_id": ctx.user_id,
                          "content": "Your note: " + text[:500]})
    return items


# ------------------------------------------------------------------- gates
def _state(request: Request):
    return getattr(request.app.state, "multiuser", None)


def gate_chat_request(request: Request, message: str,
                      body=None) -> JSONResponse | None:
    """Real chat entry point gate (api/__init__.py POST /api/chat).

    Member: cross-user tripwire refuse, daily quota consume, aur chat
    temporary force (owner conversations table me kuch nahi likhta).
    Owner/desktop/device: koi rok nahi. Returns None = jaane do.
    """
    if not is_member(request):
        return None
    if detect_cross_user_request(message or ""):
        return JSONResponse({"error": REFUSAL_TEXT}, status_code=403)
    state = _state(request)
    if state is not None:
        try:
            state["quota"].check_and_consume(ctx_from_request(request))
        except QuotaExceeded as e:
            return JSONResponse({"error": str(e)}, status_code=429)
    if body is not None:
        # Member chat kabhi owner-scope conversations me persist nahi.
        try:
            body.temporary = True
        except Exception:
            pass
    return None


def gate_tool_request(request: Request, tool: str,
                      args: dict | None = None) -> JSONResponse | None:
    """Real tool entry point gate (api/__init__.py POST /api/tools/run).
    Lock 2: member ke liye owner-only tool / dusre ka resource / path
    escape = 404 + refusal. Middleware member ko /api/tools/run par
    pehle hi 404 deta hai; ye dusri deewar hai."""
    ctx = ctx_from_request(request)
    if ctx is None:
        return None  # desktop/device = owner ki machine
    state = _state(request)
    base = state["data_dir"] if state else Path(".")
    decision = ToolGate(base).authorize(ctx, tool, args or {})
    if decision.allowed:
        return None
    return JSONResponse({"error": decision.refusal}, status_code=404)


def run_visible(request: Request, run) -> bool:
    """Chat run polling: member sirf apna run dekh sakta hai."""
    actor = actor_of(request)
    if actor is None or not is_member(request):
        return True
    return getattr(run, "mu_user_id", None) == str(actor["id"])


# ------------------------------------------------- admin45 over auth_v2
class AuthV2AdminStore:
    """admin45 ports ka auth_v2 implementation. Identity ka sach
    auth_v2_users hai; yahan sirf admin meta (quota bytes record,
    audit, exports, recovery codes, tombstones) ke chhote table hain.
    UserRecord.email field me login NAME aata hai (auth_v2 me email
    identity hai hi nahi) — panel me wahi dikhega."""

    identity_delegate = True     # invite claim/reset auth_v2 routes se
    invite_ttl_hours = 24        # roadmap; admin45 ka 72h nahi
    reset_expires_minutes = 30   # auth_v2 reset link

    def __init__(self, auth: AuthService, db_path, quota: QuotaLimiter):
        self.auth = auth
        self.db_path = Path(db_path)
        self.quota = quota
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS mu_user_meta (
                    user_id TEXT PRIMARY KEY,
                    quota_bytes INTEGER NOT NULL DEFAULT 0,
                    used_bytes INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS mu_admin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
                    actor_id TEXT NOT NULL, action TEXT NOT NULL,
                    target_id TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS mu_admin_exports (
                    export_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS mu_recovery_codes (
                    code_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS mu_tombstones (
                    user_id TEXT PRIMARY KEY, email TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    deleted_by TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS mu_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
                """)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # -- users ---------------------------------------------------------
    def _record(self, conn, row) -> UserRecord:
        meta = conn.execute(
            "SELECT * FROM mu_user_meta WHERE user_id = ?",
            (str(row["id"]),)).fetchone()
        tomb = conn.execute(
            "SELECT 1 FROM mu_tombstones WHERE user_id = ?",
            (str(row["id"]),)).fetchone()
        return UserRecord(
            user_id=str(row["id"]), email=row["name"], role=row["role"],
            status="deleted" if tomb else row["status"],
            quota_bytes=int(meta["quota_bytes"]) if meta else 0,
            used_bytes=int(meta["used_bytes"]) if meta else 0,
            created_at=row["created_at"], last_login_at="")

    def get_user(self, user_id: str) -> UserRecord | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM auth_v2_users WHERE id = ?",
                (user_id,)).fetchone()
            return self._record(conn, row) if row else None

    def get_by_email(self, email: str) -> UserRecord | None:
        # auth_v2 identity = name; "email" yahan login name hai.
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM auth_v2_users WHERE name_norm = ?",
                (" ".join((email or "").split()).casefold(),)).fetchone()
            return self._record(conn, row) if row else None

    def list_users(self) -> list[UserRecord]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM auth_v2_users ORDER BY id").fetchall()
            return [self._record(conn, r) for r in rows]

    def create_user(self, email: str, role: str = "member",
                    password: str = "") -> UserRecord:
        raise AdminError(
            "users join by invite claim (POST /auth/invite/claim)", 400)

    def update_user(self, user: UserRecord) -> None:
        if user.role == "admin":
            raise AdminError(
                "there is no admin role in auth_v2 (owner/member only)", 400)
        with self._lock, self._conn() as conn:
            if user.status in ("active", "suspended"):
                conn.execute(
                    "UPDATE auth_v2_users SET role = ?, status = ?"
                    " WHERE id = ?",
                    (user.role, user.status, user.user_id))
            conn.execute(
                "INSERT INTO mu_user_meta (user_id, quota_bytes, used_bytes)"
                " VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
                " quota_bytes = excluded.quota_bytes,"
                " used_bytes = excluded.used_bytes",
                (user.user_id, int(user.quota_bytes), int(user.used_bytes)))

    def count_owners(self) -> int:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM auth_v2_users WHERE role = 'owner'"
                " AND id NOT IN (SELECT CAST(user_id AS INTEGER)"
                " FROM mu_tombstones)").fetchone()
            return int(row[0])

    def _owner_id(self) -> int:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT id FROM auth_v2_users WHERE role = 'owner'"
                " AND status = 'active' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                raise AdminError("no active owner", 400)
            return int(row[0])

    # -- invite / reset: auth_v2 hi banata hai --------------------------
    def create_invite(self, email: str, role: str, created_by: str,
                      ttl_hours: int = 24) -> str:
        if role != "member":
            raise AdminError(
                "only members can be invited (the admin role does not exist)",
                400)
        # email label ignore: auth_v2 invite naam se claim hota hai.
        return self.auth.create_invite(int(created_by), role="member")["token"]

    def consume_invite(self, token: str):
        raise AdminError("claim via POST /auth/invite/claim", 400)

    def create_reset(self, user_id: str, ttl_hours: int = 24) -> str:
        return self.auth.create_reset_token(
            self._owner_id(), int(user_id))["token"]

    def consume_reset(self, token: str):
        raise AdminError("confirm via POST /auth/reset/confirm", 400)

    def set_password(self, user_id: str, password: str) -> None:
        # Owner recovery path (admin45 recover_owner). auth_v2 ka
        # argon2id hasher hi use hota hai, sessions revoke ke saath.
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE auth_v2_users SET password_hash = ?,"
                " password_changed_at = ? WHERE id = ?",
                (self.auth._hasher.hash(password), _now(), user_id))
            conn.execute(
                "UPDATE auth_v2_sessions SET revoked = 1 WHERE user_id = ?",
                (user_id,))

    def check_password(self, email: str, password: str):
        raise AdminError("login is POST /auth/login (auth_v2)", 400)

    # -- sessions --------------------------------------------------------
    def revoke_all_sessions(self, user_id: str) -> int:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "UPDATE auth_v2_sessions SET revoked = 1"
                " WHERE user_id = ? AND revoked = 0", (user_id,))
            return cur.rowcount

    def active_session_count(self, user_id: str) -> int:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM auth_v2_sessions"
                " WHERE user_id = ? AND revoked = 0"
                " AND absolute_expires_at > ?",
                (user_id, _now())).fetchone()
            return int(row[0])

    # -- audit -----------------------------------------------------------
    def audit(self, actor_id: str, action: str, target_id: str = "",
              detail: str = "") -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO mu_admin_audit"
                " (ts, actor_id, action, target_id, detail)"
                " VALUES (?,?,?,?,?)",
                (_now(), str(actor_id), action, str(target_id), detail))

    def list_audit(self, *, actor_id: str = "", action: str = "",
                   target_id: str = "", since: str = "", until: str = "",
                   limit: int = 200, offset: int = 0) -> list[dict]:
        where: list[str] = []
        params: list = []
        for col, val in (("actor_id", actor_id), ("action", action),
                         ("target_id", target_id)):
            if val:
                where.append(f"{col} = ?")
                params.append(str(val))
        if since:
            where.append("ts >= ?")
            params.append(since)
        if until:
            where.append("ts <= ?")
            params.append(until)
        sql = "SELECT * FROM mu_admin_audit"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
        with self._lock, self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params)]

    # -- chat / usage ------------------------------------------------------
    def read_chat(self, user_id: str, limit: int = 100) -> list[dict]:
        # Sach: real conversations table par user_id hai hi nahi abhi,
        # member chat persist bhi nahi hoti. Owner ki chat member ke
        # naam par return karna leak hota — isliye khaali, gap report me.
        return []

    def usage_summary(self, user_id: str) -> dict:
        user = self.get_user(user_id)
        ctx = UserContext(str(user_id),
                          "owner" if user and user.role == "owner" else "user")
        return {
            "user_id": str(user_id),
            "requests_today": self.quota.used(ctx),
            "daily_limit": None if ctx.is_owner else self.quota.daily_limit,
            "quota_bytes": user.quota_bytes if user else 0,
            "used_bytes": user.used_bytes if user else 0,
        }

    def reserve_quota(self, user_id: str, nbytes: int) -> bool:
        raise AdminError(
            "byte quota is not wired; there is one limiter: 100 requests/day", 400)

    def release_quota(self, user_id: str, nbytes: int) -> None:
        raise AdminError(
            "byte quota is not wired; there is one limiter: 100 requests/day", 400)

    # -- recovery codes ----------------------------------------------------
    def create_recovery_codes(self, user_id: str, count: int = 8) -> list[str]:
        codes = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}"
                 for _ in range(count)]
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM mu_recovery_codes WHERE user_id = ?",
                         (str(user_id),))
            for code in codes:
                conn.execute(
                    "INSERT INTO mu_recovery_codes VALUES (?,?,0,?)",
                    (_hash(code), str(user_id), _now()))
        return codes

    def use_recovery_code(self, user_id: str, code: str,
                          consume: bool = True) -> bool:
        digest = _hash((code or "").strip().lower())
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT used FROM mu_recovery_codes"
                " WHERE code_hash = ? AND user_id = ?",
                (digest, str(user_id))).fetchone()
            if not row or row["used"]:
                return False
            if consume:
                conn.execute(
                    "UPDATE mu_recovery_codes SET used = 1"
                    " WHERE code_hash = ?", (digest,))
            return True

    # -- export / wipe / tombstones ---------------------------------------
    def record_export(self, user_id: str, data: bytes, created_by: str) -> str:
        export_id = uuid.uuid4().hex
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO mu_admin_exports VALUES (?,?,?,?,?)",
                (export_id, str(user_id), hashlib.sha256(data).hexdigest(),
                 _now(), str(created_by)))
        return export_id

    def latest_export(self, user_id: str) -> dict | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM mu_admin_exports WHERE user_id = ?"
                " ORDER BY created_at DESC LIMIT 1",
                (str(user_id),)).fetchone()
            return dict(row) if row else None

    def export_user_data(self, user_id: str) -> bytes:
        user = self.get_user(user_id)
        with self._lock, self._conn() as conn:
            notes = [dict(r) for r in conn.execute(
                "SELECT id, title, body, created_at FROM mu_notes"
                " WHERE user_id = ? ORDER BY id", (str(user_id),))]
        payload = {"user": user.public() if user else None, "notes": notes,
                   "usage": self.usage_summary(user_id),
                   "exported_at": _now()}
        return json.dumps(payload, indent=2).encode()

    def wipe_user_data(self, user_id: str) -> dict:
        counts = {}
        with self._lock, self._conn() as conn:
            for table, col in (("mu_notes", "user_id"),
                               ("search_index", "user_id"),
                               ("usage_quota", "user_id"),
                               ("mu_recovery_codes", "user_id")):
                try:
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE {col} = ?",
                        (str(user_id),))
                    counts[table] = cur.rowcount
                except sqlite3.OperationalError:
                    counts[table] = 0  # table abhi bana hi nahi
            for table in ("auth_v2_sessions", "auth_v2_reset_tokens"):
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
                counts[table] = cur.rowcount
            user = self.get_user(user_id)
            conn.execute(
                "INSERT OR REPLACE INTO mu_tombstones VALUES (?,?,?,?)",
                (str(user_id), user.email if user else "", _now(), ""))
            conn.execute(
                "UPDATE auth_v2_users SET status = 'suspended',"
                " password_hash = '' WHERE id = ?", (user_id,))
        return counts

    def tombstones(self) -> list[dict]:
        with self._lock, self._conn() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM mu_tombstones")]

    def apply_tombstones(self, tombstones: list[dict]) -> int:
        n = 0
        for t in tombstones:
            user = self.get_user(t["user_id"])
            if user and user.status != "deleted":
                self.wipe_user_data(t["user_id"])
                n += 1
            with self._lock, self._conn() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO mu_tombstones VALUES (?,?,?,?)",
                    (t["user_id"], t["email"], t["deleted_at"],
                     t.get("deleted_by", "")))
        return n


# ------------------------------------------------------- /api/me scoped data
class NoteBody(BaseModel):
    title: str = ""
    body: str = ""


def _me_router(state: dict) -> APIRouter:
    router = APIRouter(prefix="/api/me", tags=["me"])
    lock = state["lock"]

    def ctx_or_401(request: Request):
        ctx = ctx_from_request(request)
        if ctx is None:
            return None, JSONResponse(
                {"error": "user login required (POST /auth/login)"},
                status_code=401)
        return ctx, None

    @router.get("/notes")
    def list_notes(request: Request):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        with lock:
            notes = state["store"].list(NOTES_TABLE, ctx, order_by="id")
        return {"notes": notes}

    @router.post("/notes", status_code=201)
    def create_note(body: NoteBody, request: Request):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        with lock:
            note_id = state["store"].insert(NOTES_TABLE, ctx, {
                "title": body.title, "body": body.body,
                "created_at": _now()})
            state["search"].index_doc(
                ctx, f"note:{note_id}", f"{body.title}\n{body.body}")
            note = state["store"].get(NOTES_TABLE, ctx, note_id)
        return note

    @router.get("/notes/{note_id}")
    def get_note(note_id: int, request: Request):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        with lock:
            try:
                return state["store"].get(NOTES_TABLE, ctx, note_id)
            except ResourceNotFound:
                return JSONResponse({"error": "not found"}, status_code=404)

    @router.delete("/notes/{note_id}")
    def delete_note(note_id: int, request: Request):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        with lock:
            try:
                state["store"].delete(NOTES_TABLE, ctx, note_id)
            except ResourceNotFound:
                return JSONResponse({"error": "not found"}, status_code=404)
        return {"ok": True}

    @router.get("/search")
    def search(request: Request, q: str = ""):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        with lock:
            results = state["search"].search(ctx, q) if q else []
        return {"results": results}

    @router.get("/usage")
    def usage(request: Request):
        ctx, err = ctx_or_401(request)
        if err:
            return err
        return state["admin_store"].usage_summary(ctx.user_id)

    return router


# ------------------------------------------------------------------ install
def install(app, *, db_path, data_dir, secure_cookie: bool = True,
            trusted_proxies=(), backup_dir=None,
            start_backup_scheduler: bool = True) -> dict:
    """main.py se ek call: auth + admin + /api/me mount, state set.
    Access middleware app.state.auth_v2 se od_user_session verify
    karta hai (har request DB check, suspend turant)."""
    db_path = Path(db_path)
    data_dir = Path(data_dir)
    auth = AuthService(db_path)
    quota_conn = sqlite3.connect(str(db_path), check_same_thread=False)
    quota = QuotaLimiter(quota_conn)
    admin_store = AuthV2AdminStore(auth, db_path, quota)
    scoped_conn = sqlite3.connect(str(db_path), check_same_thread=False)
    state = {
        "auth": auth, "quota": quota, "admin_store": admin_store,
        "store": ScopedStore(scoped_conn),
        "search": UserSearchIndex(scoped_conn),
        "lock": threading.Lock(), "data_dir": data_dir,
        "db_path": db_path,
    }
    admin_service = AdminService(admin_store)

    def current_actor(request: Request):
        # Admin router owner-only: member actor = None = 401.
        actor = actor_of(request)
        if actor and actor.get("role") == "owner":
            return str(actor["id"])
        return None

    app.state.auth_v2 = auth
    app.state.multiuser = state
    app.include_router(make_router(
        auth, secure_cookie=secure_cookie,
        trusted_proxies=trusted_proxies))
    app.include_router(build_admin_router(admin_service, current_actor))
    app.include_router(_me_router(state))

    # G5: encrypted daily backup. Scheduler tabhi jab backup_dir
    # diya ho; passphrase set na ho to tick kuch nahi karta aur
    # status sach bolta hai (plain backup kabhi nahi).
    if backup_dir is not None:
        from .multiuser_backup import (
            BackupConfigError, BackupScheduler, backup_status,
            run_backup_now)
        scheduler = BackupScheduler(
            db_path, data_dir, backup_dir,
            tombstones_fn=admin_store.tombstones)
        state["backup_scheduler"] = scheduler
        state["backup_dir"] = Path(backup_dir)
        if start_backup_scheduler:
            scheduler.start()

        backup_router = APIRouter(prefix="/api/admin45",
                                  tags=["admin45-backup"])

        @backup_router.get("/backup-status")
        def backup_status_route(request: Request):
            if current_actor(request) is None:
                return JSONResponse({"error": "login required"},
                                    status_code=401)
            out = backup_status(data_dir, backup_dir)
            out["last_error"] = scheduler.last_error
            return out

        @backup_router.post("/backup-run")
        def backup_run_route(request: Request):
            if current_actor(request) is None:
                return JSONResponse({"error": "login required"},
                                    status_code=401)
            try:
                return run_backup_now(
                    db_path, data_dir, backup_dir,
                    tombstones=admin_store.tombstones())
            except BackupConfigError as e:
                return JSONResponse({"error": str(e)}, status_code=400)

        app.include_router(backup_router)
    return state
