"""Reference SQLite store implementing the Phase 0-3 ports.

Own tables, all prefixed ``admin45_`` so they cannot collide with
Phase 0-3 schema. Thread-safe: one connection, one lock, WAL off
(tests use temp files). Quota reservation uses BEGIN IMMEDIATE so two
concurrent reservations cannot both pass (see hardening tests).

Passwords: PBKDF2-HMAC-SHA256, per-user salt. Tokens (invite, reset,
recovery codes): only SHA-256 hashes are stored, never the raw value.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .interfaces import UserRecord

_PBKDF2_ROUNDS = 200_000


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).isoformat()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt,
                              _PBKDF2_ROUNDS)
    return f"pbkdf2${_PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, rounds, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                  bytes.fromhex(salt_hex), int(rounds))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


# A real hash of a random password: verifying against it costs the same
# as a real user, so "no such account" is not faster than "wrong
# password" (enumeration hardening).
_DUMMY_HASH = hash_password(secrets.token_hex(16))


class Admin45Store:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.isolation_level = None  # explicit BEGIN where needed
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS admin45_users(
              user_id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
              role TEXT NOT NULL, status TEXT NOT NULL,
              quota_bytes INTEGER NOT NULL DEFAULT 0,
              used_bytes INTEGER NOT NULL DEFAULT 0,
              password_hash TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL, last_login_at TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS admin45_sessions(
              session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              created_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS admin45_invites(
              token_hash TEXT PRIMARY KEY, email TEXT NOT NULL,
              role TEXT NOT NULL, expires_at TEXT NOT NULL,
              used INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admin45_resets(
              token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS admin45_audit(
              id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
              actor_id TEXT NOT NULL, action TEXT NOT NULL,
              target_id TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS admin45_chat(
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
              ts TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admin45_usage(
              user_id TEXT NOT NULL, day TEXT NOT NULL,
              requests INTEGER NOT NULL DEFAULT 0,
              tokens INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(user_id, day));
            CREATE TABLE IF NOT EXISTS admin45_login_attempts(
              id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL,
              ip TEXT NOT NULL, ts TEXT NOT NULL, success INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS admin45_recovery_codes(
              code_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admin45_exports(
              export_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
              created_by TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admin45_tombstones(
              user_id TEXT PRIMARY KEY, email TEXT NOT NULL,
              deleted_at TEXT NOT NULL, deleted_by TEXT NOT NULL);
            """)

    # -- users ------------------------------------------------------
    def _row_user(self, r: sqlite3.Row) -> UserRecord:
        return UserRecord(r["user_id"], r["email"], r["role"], r["status"],
                          r["quota_bytes"], r["used_bytes"],
                          r["created_at"], r["last_login_at"])

    def create_user(self, email: str, role: str = "member",
                    password: str = "") -> UserRecord:
        email = email.strip().lower()
        user = UserRecord(uuid.uuid4().hex, email, role, "active",
                          created_at=now_iso())
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_users VALUES (?,?,?,?,0,0,?,?,?)",
                (user.user_id, email, role, "active",
                 hash_password(password) if password else "",
                 user.created_at, ""))
        return user

    def get_user(self, user_id: str) -> UserRecord | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM admin45_users WHERE user_id=?",
                (user_id,)).fetchone()
        return self._row_user(r) if r else None

    def get_by_email(self, email: str) -> UserRecord | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM admin45_users WHERE email=?",
                (email.strip().lower(),)).fetchone()
        return self._row_user(r) if r else None

    def list_users(self) -> list[UserRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM admin45_users ORDER BY created_at, email"
            ).fetchall()
        return [self._row_user(r) for r in rows]

    def update_user(self, user: UserRecord) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE admin45_users SET role=?, status=?, quota_bytes=?,"
                " used_bytes=?, last_login_at=? WHERE user_id=?",
                (user.role, user.status, user.quota_bytes, user.used_bytes,
                 user.last_login_at, user.user_id))

    def count_owners(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM admin45_users"
                " WHERE role='owner' AND status!='deleted'").fetchone()[0]

    def set_password(self, user_id: str, password: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE admin45_users SET password_hash=? WHERE user_id=?",
                (hash_password(password), user_id))

    def check_password(self, email: str, password: str) -> UserRecord | None:
        """Enumeration-safe: unknown email, suspended/deleted account and
        wrong password all return None after the same PBKDF2 cost."""
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM admin45_users WHERE email=?",
                (email.strip().lower(),)).fetchone()
        stored = r["password_hash"] if r and r["password_hash"] else _DUMMY_HASH
        ok = verify_password(password, stored)
        if not r or not ok or r["status"] != "active":
            return None
        return self._row_user(r)

    # -- sessions (SessionRevoker port) -----------------------------
    def create_session(self, user_id: str) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_sessions VALUES (?,?,?,0)",
                (hash_token(sid), user_id, now_iso()))
        return sid

    def session_valid(self, session_token: str) -> str | None:
        """Returns user_id only if session live AND user still active.
        This is what makes suspend effective on the very next request
        even if a revoke was somehow missed."""
        with self._lock:
            r = self._conn.execute(
                "SELECT s.user_id, u.status FROM admin45_sessions s"
                " JOIN admin45_users u ON u.user_id=s.user_id"
                " WHERE s.session_id=? AND s.revoked=0",
                (hash_token(session_token),)).fetchone()
        if not r or r["status"] != "active":
            return None
        return r["user_id"]

    def revoke_all_sessions(self, user_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE admin45_sessions SET revoked=1"
                " WHERE user_id=? AND revoked=0", (user_id,))
            return cur.rowcount

    def active_session_count(self, user_id: str) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM admin45_sessions"
                " WHERE user_id=? AND revoked=0", (user_id,)).fetchone()[0]

    # -- invites / resets -------------------------------------------
    def create_invite(self, email: str, role: str, created_by: str,
                      ttl_hours: int = 72) -> str:
        token = secrets.token_urlsafe(32)
        exp = now_iso(datetime.now(UTC) + timedelta(hours=ttl_hours))
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_invites VALUES (?,?,?,?,0,?)",
                (hash_token(token), email.strip().lower(), role, exp,
                 created_by))
        return token

    def consume_invite(self, token: str) -> tuple[str, str] | None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                r = self._conn.execute(
                    "SELECT * FROM admin45_invites WHERE token_hash=?",
                    (hash_token(token),)).fetchone()
                if not r or r["used"] or r["expires_at"] < now_iso():
                    self._conn.execute("ROLLBACK")
                    return None
                self._conn.execute(
                    "UPDATE admin45_invites SET used=1 WHERE token_hash=?",
                    (hash_token(token),))
                self._conn.execute("COMMIT")
                return r["email"], r["role"]
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def create_reset(self, user_id: str, ttl_hours: int = 24) -> str:
        token = secrets.token_urlsafe(32)
        exp = now_iso(datetime.now(UTC) + timedelta(hours=ttl_hours))
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_resets VALUES (?,?,?,0)",
                (hash_token(token), user_id, exp))
        return token

    def consume_reset(self, token: str) -> str | None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                r = self._conn.execute(
                    "SELECT * FROM admin45_resets WHERE token_hash=?",
                    (hash_token(token),)).fetchone()
                if not r or r["used"] or r["expires_at"] < now_iso():
                    self._conn.execute("ROLLBACK")
                    return None
                self._conn.execute(
                    "UPDATE admin45_resets SET used=1 WHERE token_hash=?",
                    (hash_token(token),))
                self._conn.execute("COMMIT")
                return r["user_id"]
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # -- audit / logs -------------------------------------------------
    def audit(self, actor_id: str, action: str, target_id: str = "",
              detail: str = "") -> None:
        from .hardening import redact  # local: avoids a cycle at import
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_audit(ts,actor_id,action,target_id,detail)"
                " VALUES (?,?,?,?,?)",
                (now_iso(), actor_id, action, target_id, redact(detail)))

    def list_audit(self, *, actor_id: str = "", action: str = "",
                   target_id: str = "", since: str = "", until: str = "",
                   limit: int = 200, offset: int = 0) -> list[dict]:
        sql = "SELECT * FROM admin45_audit WHERE 1=1"
        args: list = []
        for col, val in (("actor_id", actor_id), ("action", action),
                         ("target_id", target_id)):
            if val:
                sql += f" AND {col}=?"; args.append(val)
        if since:
            sql += " AND ts>=?"; args.append(since)
        if until:
            sql += " AND ts<=?"; args.append(until)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args += [max(1, min(limit, 1000)), max(0, offset)]
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    # -- chat / usage (ports) ----------------------------------------
    def add_chat(self, user_id: str, role: str, text: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_chat(user_id,ts,role,text) VALUES (?,?,?,?)",
                (user_id, now_iso(), role, text))

    def read_chat(self, user_id: str, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts,role,text FROM admin45_chat WHERE user_id=?"
                " ORDER BY id LIMIT ?", (user_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def record_usage(self, user_id: str, requests: int = 1,
                     tokens: int = 0) -> None:
        day = datetime.now(UTC).date().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_usage VALUES (?,?,?,?)"
                " ON CONFLICT(user_id,day) DO UPDATE SET"
                " requests=requests+excluded.requests,"
                " tokens=tokens+excluded.tokens",
                (user_id, day, requests, tokens))

    def usage_summary(self, user_id: str) -> dict:
        with self._lock:
            r = self._conn.execute(
                "SELECT COALESCE(SUM(requests),0), COALESCE(SUM(tokens),0)"
                " FROM admin45_usage WHERE user_id=?", (user_id,)).fetchone()
            user = self.get_user(user_id)
        return {"user_id": user_id, "requests": r[0], "tokens": r[1],
                "used_bytes": user.used_bytes if user else 0,
                "quota_bytes": user.quota_bytes if user else 0}

    # -- quota: atomic reservation ------------------------------------
    def reserve_quota(self, user_id: str, nbytes: int) -> bool:
        """Check-and-charge in ONE immediate transaction: concurrent
        callers serialise, so used_bytes can never pass quota_bytes."""
        if nbytes < 0:
            raise ValueError("nbytes must be >= 0")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                r = self._conn.execute(
                    "SELECT quota_bytes, used_bytes, status"
                    " FROM admin45_users WHERE user_id=?",
                    (user_id,)).fetchone()
                if not r or r["status"] != "active":
                    self._conn.execute("ROLLBACK"); return False
                if r["quota_bytes"] and r["used_bytes"] + nbytes > r["quota_bytes"]:
                    self._conn.execute("ROLLBACK"); return False
                self._conn.execute(
                    "UPDATE admin45_users SET used_bytes=used_bytes+?"
                    " WHERE user_id=?", (nbytes, user_id))
                self._conn.execute("COMMIT"); return True
            except Exception:
                self._conn.execute("ROLLBACK"); raise

    def release_quota(self, user_id: str, nbytes: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE admin45_users SET used_bytes=MAX(0,used_bytes-?)"
                " WHERE user_id=?", (nbytes, user_id))

    # -- login attempts (brute-force) ---------------------------------
    def record_login_attempt(self, email: str, ip: str, success: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_login_attempts(email,ip,ts,success)"
                " VALUES (?,?,?,?)",
                (email.strip().lower(), ip, now_iso(), int(success)))

    def recent_failures(self, email: str, ip: str, since: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts FROM admin45_login_attempts WHERE success=0"
                " AND ts>=? AND (email=? OR ip=?) ORDER BY ts",
                (since, email.strip().lower(), ip)).fetchall()
        return [r[0] for r in rows]

    def last_success_ts(self, email: str) -> str:
        with self._lock:
            r = self._conn.execute(
                "SELECT MAX(ts) FROM admin45_login_attempts"
                " WHERE email=? AND success=1",
                (email.strip().lower(),)).fetchone()
        return r[0] or ""

    # -- recovery codes (owner) ----------------------------------------
    def create_recovery_codes(self, user_id: str, count: int = 8) -> list[str]:
        codes = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}"
                 for _ in range(count)]
        with self._lock:
            self._conn.execute(
                "DELETE FROM admin45_recovery_codes WHERE user_id=?",
                (user_id,))
            for c in codes:
                self._conn.execute(
                    "INSERT INTO admin45_recovery_codes VALUES (?,?,0,?)",
                    (hash_token(c), user_id, now_iso()))
        return codes

    def use_recovery_code(self, user_id: str, code: str,
                          consume: bool = True) -> bool:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                r = self._conn.execute(
                    "SELECT used FROM admin45_recovery_codes"
                    " WHERE code_hash=? AND user_id=?",
                    (hash_token(code.strip().lower()), user_id)).fetchone()
                if not r or r["used"]:
                    self._conn.execute("ROLLBACK"); return False
                if consume:
                    self._conn.execute(
                        "UPDATE admin45_recovery_codes SET used=1"
                        " WHERE code_hash=?",
                        (hash_token(code.strip().lower()),))
                self._conn.execute("COMMIT"); return True
            except Exception:
                self._conn.execute("ROLLBACK"); raise

    # -- export / wipe / tombstones ------------------------------------
    def record_export(self, user_id: str, data: bytes, created_by: str) -> str:
        export_id = uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin45_exports VALUES (?,?,?,?,?)",
                (export_id, user_id, hashlib.sha256(data).hexdigest(),
                 now_iso(), created_by))
        return export_id

    def latest_export(self, user_id: str) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM admin45_exports WHERE user_id=?"
                " ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
        return dict(r) if r else None

    def export_user_data(self, user_id: str) -> bytes:
        user = self.get_user(user_id)
        payload = {
            "user": user.public() if user else None,
            "chat": self.read_chat(user_id, limit=100000),
            "usage": self.usage_summary(user_id),
            "exported_at": now_iso(),
        }
        return json.dumps(payload, indent=2).encode()

    def wipe_user_data(self, user_id: str) -> dict:
        """Delete the user's own rows; keep the audit trail and a
        tombstone (so a backup restore cannot resurrect them)."""
        with self._lock:
            counts = {}
            for table in ("admin45_chat", "admin45_usage",
                          "admin45_sessions", "admin45_recovery_codes"):
                cur = self._conn.execute(
                    f"DELETE FROM {table} WHERE user_id=?", (user_id,))
                counts[table] = cur.rowcount
            user = self.get_user(user_id)
            if user:
                self._conn.execute(
                    "INSERT OR REPLACE INTO admin45_tombstones VALUES (?,?,?,?)",
                    (user_id, user.email, now_iso(), ""))
                self._conn.execute(
                    "UPDATE admin45_users SET status='deleted',"
                    " password_hash='', used_bytes=0 WHERE user_id=?",
                    (user_id,))
        return counts

    def tombstones(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM admin45_tombstones").fetchall()
        return [dict(r) for r in rows]

    def apply_tombstones(self, tombstones: list[dict]) -> int:
        """After a restore: re-delete anyone deleted after the backup
        was taken. Returns how many users were re-wiped."""
        n = 0
        for t in tombstones:
            user = self.get_user(t["user_id"])
            if user and user.status != "deleted":
                self.wipe_user_data(t["user_id"]); n += 1
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO admin45_tombstones VALUES (?,?,?,?)",
                    (t["user_id"], t["email"], t["deleted_at"],
                     t.get("deleted_by", "")))
        return n
