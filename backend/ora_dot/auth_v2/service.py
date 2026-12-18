"""Phase 1 (V2) users / invite / login — service core.

Self-contained on purpose: this lane runs in parallel with Phase 0
(access.py / pairing.py / sessions.py / main.py), so nothing here
imports or edits those files. The integrator mounts ``router`` and
calls ``verify_session`` per request (see
docs/auth-v2-phase1-integration.md).

Rules implemented (V2 spec):
- users table; invite = one-time 128-bit token, SHA-256 hash only in
  the DB, 24 h expiry; claim = name + password (argon2id, min 10).
- One generic error for unknown user / wrong password / suspended /
  bad-or-used-or-expired invite — no enumeration. A dummy argon2
  verify runs for unknown users so timing does not leak either.
- Login rotates the session (any presented session is revoked) and
  mints a fresh 256-bit token, hash only in the DB.
- Cookie flags live in router.py: Secure, HttpOnly, SameSite=Lax.
- Session idle limit 30 min (sliding), absolute limit 14 days.
- Password change and password reset revoke ALL sessions.
- Reset link: one-time, 30 min, hash only.
- Sessions can be listed and revoked (own; owner: anyone's).
- Every verify hits the DB, so suspending a user kills their live
  session on the very next request. Suspend also revokes sessions,
  so unsuspend never revives an old cookie.
- Rate limit: 5 wrong invite claims / logins lock that IP (login:
  IP and IP+name) for 15 minutes. The lockout answer is the same
  generic error, so it cannot be used to enumerate either.
- Owner recovery is local-console only (cli.py): whoever can read
  the DB file on the owner's own computer can reset the owner.

Tables are ``auth_v2_*`` and CREATE TABLE IF NOT EXISTS
(version-neutral, like device_sessions): no schema version is
claimed, so this cannot collide with a parallel lane's migration.
"""

import hashlib
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError

INVITE_TTL = timedelta(hours=24)
INVITE_TOKEN_BYTES = 16            # 128-bit
RESET_TTL = timedelta(minutes=30)
SESSION_TOKEN_BYTES = 32           # 256-bit
SESSION_IDLE = timedelta(minutes=30)
SESSION_ABSOLUTE = timedelta(days=14)
PASSWORD_MIN_LENGTH = 10
NAME_MAX_LENGTH = 80
RATE_LIMIT_FAILURES = 5
# G4: the IP-only bucket gets a higher threshold. Behind a tunnel /
# shared NAT many real users share one bucket key; 5 failures from
# one person must not lock out everyone. The IP+subject bucket stays
# at 5, so guessing one account's password still locks fast, and a
# password-spray across many names still trips the IP bucket at 25.
RATE_LIMIT_IP_FAILURES = 25
RATE_LIMIT_LOCK = timedelta(minutes=15)

GENERIC_LOGIN_ERROR = "invalid credentials"
GENERIC_INVITE_ERROR = "invalid or expired invite"
GENERIC_RESET_ERROR = "invalid or expired reset link"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_v2_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner','member')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
    created_at TEXT NOT NULL,
    password_changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_v2_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner','member')),
    created_by INTEGER REFERENCES auth_v2_users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    used_by INTEGER REFERENCES auth_v2_users(id),
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth_v2_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_v2_users(id),
    token_hash TEXT NOT NULL UNIQUE,
    user_agent TEXT NOT NULL DEFAULT '',
    ip_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_auth_v2_sessions_user
    ON auth_v2_sessions(user_id, revoked);
CREATE TABLE IF NOT EXISTS auth_v2_reset_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_v2_users(id),
    token_hash TEXT NOT NULL UNIQUE,
    created_by INTEGER REFERENCES auth_v2_users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth_v2_rate_limits (
    key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    updated_at TEXT NOT NULL
);
-- G6: owner bootstrap / recovery audit. Actor + action + user id
-- only — never a password, token or code. Append-only from the app.
CREATE TABLE IF NOT EXISTS auth_v2_audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    user_id INTEGER,
    detail TEXT NOT NULL DEFAULT ''
);
"""


class AuthError(Exception):
    """Generic, enumeration-safe auth failure."""


class ValidationError(Exception):
    """Bad input the caller may safely be told about (e.g. short pw)."""


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _norm_name(name: str) -> str:
    return " ".join((name or "").split()).casefold()


class AuthService:
    def __init__(self, db_path, now_fn=None, argon2_time=3,
                 argon2_memory_kib=65536, argon2_parallelism=4):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._hasher = PasswordHasher(
            time_cost=argon2_time, memory_cost=argon2_memory_kib,
            parallelism=argon2_parallelism, type=Type.ID)
        # Verified against for unknown users, so a login attempt costs
        # the same argon2 work whether the name exists or not.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(24))
        with self._lock, self._conn() as conn:
            conn.executescript(_SCHEMA)

    # -- plumbing ------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _now(self) -> datetime:
        return self._now_fn()

    @staticmethod
    def _public_user(row) -> dict:
        return {"id": row["id"], "name": row["name"], "role": row["role"],
                "status": row["status"], "created_at": row["created_at"]}

    def _validate_name_password(self, name, password):
        clean = " ".join((name or "").split())
        if not clean or len(clean) > NAME_MAX_LENGTH:
            raise ValidationError("a name is required")
        if not password or len(password) < PASSWORD_MIN_LENGTH:
            raise ValidationError(
                f"password must be at least {PASSWORD_MIN_LENGTH} characters")
        return clean

    def _require_owner(self, conn, actor_id):
        row = conn.execute(
            "SELECT * FROM auth_v2_users WHERE id = ?", (actor_id,)).fetchone()
        if row is None or row["role"] != "owner" or row["status"] != "active":
            raise AuthError("owner access required")
        return row

    # -- rate limiting ---------------------------------------------------
    # Keys never store a raw IP or a tried secret: IP and subject are
    # hashed. A lock is not extended by attempts made during it.

    def _rate_keys(self, scope, ip, subject=""):
        # (key, failure threshold) pairs — see RATE_LIMIT_IP_FAILURES.
        ip_hash = _hash_token(ip or "unknown")
        keys = [(f"{scope}:ip:{ip_hash}", RATE_LIMIT_IP_FAILURES)]
        if subject:
            keys.append((f"{scope}:ip+subject:{ip_hash}:"
                         f"{_hash_token(subject)}", RATE_LIMIT_FAILURES))
        else:
            # Invite/reset guessing has no subject: keep the strict
            # threshold on the IP bucket itself.
            keys = [(keys[0][0], RATE_LIMIT_FAILURES)]
        return keys

    def _rate_locked(self, conn, keys) -> bool:
        now = self._now()
        for key, _threshold in keys:
            row = conn.execute(
                "SELECT locked_until FROM auth_v2_rate_limits WHERE key = ?",
                (key,)).fetchone()
            if row and row["locked_until"] and \
                    datetime.fromisoformat(row["locked_until"]) > now:
                return True
        return False

    def _rate_fail(self, conn, keys):
        now = self._now()
        for key, threshold in keys:
            row = conn.execute(
                "SELECT failures, locked_until FROM auth_v2_rate_limits"
                " WHERE key = ?", (key,)).fetchone()
            failures, locked_until = 0, None
            if row:
                locked_until = row["locked_until"]
                if locked_until and \
                        datetime.fromisoformat(locked_until) > now:
                    continue  # already locked; do not extend it
                # An expired lock resets the counter.
                failures = 0 if locked_until else row["failures"]
                locked_until = None
            failures += 1
            if failures >= threshold:
                locked_until = (now + RATE_LIMIT_LOCK).isoformat()
                failures = 0
            conn.execute(
                "INSERT INTO auth_v2_rate_limits"
                " (key, failures, locked_until, updated_at) VALUES (?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET failures=excluded.failures,"
                " locked_until=excluded.locked_until,"
                " updated_at=excluded.updated_at",
                (key, failures, locked_until, now.isoformat()))
        # Callers raise AuthError right after this; the connection
        # context manager would roll the failure count back.
        conn.commit()

    def _rate_clear(self, conn, keys):
        for key, _threshold in keys:
            conn.execute("DELETE FROM auth_v2_rate_limits WHERE key = ?", (key,))

    def _audit(self, conn, actor, action, user_id, detail=""):
        conn.execute(
            "INSERT INTO auth_v2_audit_events"
            " (ts, actor, action, user_id, detail) VALUES (?,?,?,?,?)",
            (self._now().isoformat(), actor, action, user_id, detail))

    def owner_status(self) -> dict:
        """G6 status: owner hai ya nahi, kitne user, kitne live
        session. Koi secret nahi. Public bootstrap-status route sirf
        owner_exists boolean deta hai; poora status CLI/owner ka hai."""
        with self._lock, self._conn() as conn:
            owner = conn.execute(
                "SELECT id, name, status, created_at FROM auth_v2_users"
                " WHERE role='owner' ORDER BY id LIMIT 1").fetchone()
            users = conn.execute(
                "SELECT COUNT(*) FROM auth_v2_users").fetchone()[0]
            sessions = conn.execute(
                "SELECT COUNT(*) FROM auth_v2_sessions WHERE revoked=0"
                " AND absolute_expires_at > ?",
                (self._now().isoformat(),)).fetchone()[0]
            return {
                "owner_exists": owner is not None,
                "owner": ({"id": owner["id"], "name": owner["name"],
                           "status": owner["status"],
                           "created_at": owner["created_at"]}
                          if owner else None),
                "users": users, "active_sessions": sessions,
            }

    # -- owner bootstrap / recovery (local console calls these) ----------

    def bootstrap_owner(self, name, password) -> dict:
        clean = self._validate_name_password(name, password)
        now = self._now()
        with self._lock, self._conn() as conn:
            if conn.execute("SELECT 1 FROM auth_v2_users WHERE role='owner'"
                            ).fetchone():
                raise AuthError("owner already exists")
            cur = conn.execute(
                "INSERT INTO auth_v2_users (name, name_norm, password_hash,"
                " role, status, created_at, password_changed_at)"
                " VALUES (?,?,?,'owner','active',?,?)",
                (clean, _norm_name(clean), self._hasher.hash(password),
                 now.isoformat(), now.isoformat()))
            self._audit(conn, "local-console", "owner-bootstrap",
                        cur.lastrowid)
            row = conn.execute("SELECT * FROM auth_v2_users WHERE id = ?",
                               (cur.lastrowid,)).fetchone()
            return self._public_user(row)

    def recover_owner(self, name, password) -> dict:
        """Local-console recovery: create the owner, or reset their
        password and revoke every session. No network path calls this;
        holding the DB file on the owner's computer is the proof."""
        clean = self._validate_name_password(name, password)
        now = self._now()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM auth_v2_users WHERE role='owner'"
                " ORDER BY id LIMIT 1").fetchone()
            clash = conn.execute(
                "SELECT id FROM auth_v2_users WHERE name_norm = ?",
                (_norm_name(clean),)).fetchone()
            if clash is not None and (row is None
                                      or clash["id"] != row["id"]):
                raise ValidationError(
                    "that name belongs to another user — use the owner's old "
                    "name or choose a different name")
            if row is None:
                cur = conn.execute(
                    "INSERT INTO auth_v2_users (name, name_norm,"
                    " password_hash, role, status, created_at,"
                    " password_changed_at)"
                    " VALUES (?,?,?,'owner','active',?,?)",
                    (clean, _norm_name(clean), self._hasher.hash(password),
                     now.isoformat(), now.isoformat()))
                user_id = cur.lastrowid
            else:
                user_id = row["id"]
                conn.execute(
                    "UPDATE auth_v2_users SET name=?, name_norm=?,"
                    " password_hash=?, status='active',"
                    " password_changed_at=? WHERE id=?",
                    (clean, _norm_name(clean), self._hasher.hash(password),
                     now.isoformat(), user_id))
                conn.execute(
                    "UPDATE auth_v2_sessions SET revoked=1 WHERE user_id=?",
                    (user_id,))
                conn.execute(
                    "UPDATE auth_v2_reset_tokens SET revoked=1"
                    " WHERE user_id=? AND used_at IS NULL", (user_id,))
            self._audit(conn, "local-console",
                        "owner-bootstrap" if row is None
                        else "owner-recovery", user_id,
                        "all sessions revoked" if row is not None else "")
            row = conn.execute("SELECT * FROM auth_v2_users WHERE id = ?",
                               (user_id,)).fetchone()
            return self._public_user(row)

    # -- invites -----------------------------------------------------------

    def create_invite(self, actor_id, role="member") -> dict:
        if role not in ("owner", "member"):
            raise ValidationError("unknown role")
        now = self._now()
        token = secrets.token_urlsafe(INVITE_TOKEN_BYTES)  # 128-bit
        with self._lock, self._conn() as conn:
            self._require_owner(conn, actor_id)
            conn.execute(
                "INSERT INTO auth_v2_invites (token_hash, role, created_by,"
                " created_at, expires_at) VALUES (?,?,?,?,?)",
                (_hash_token(token), role, actor_id, now.isoformat(),
                 (now + INVITE_TTL).isoformat()))
        return {"token": token,
                "expires_at": (now + INVITE_TTL).isoformat(), "role": role}

    def claim_invite(self, token, name, password, ip="") -> dict:
        clean = self._validate_name_password(name, password)
        now = self._now()
        keys = self._rate_keys("invite", ip)
        with self._lock, self._conn() as conn:
            if self._rate_locked(conn, keys):
                raise AuthError(GENERIC_INVITE_ERROR)
            invite = conn.execute(
                "SELECT * FROM auth_v2_invites WHERE token_hash = ?",
                (_hash_token(token or ""),)).fetchone()
            usable = (invite is not None and not invite["revoked"]
                      and invite["used_at"] is None
                      and datetime.fromisoformat(invite["expires_at"]) > now)
            name_taken = conn.execute(
                "SELECT 1 FROM auth_v2_users WHERE name_norm = ?",
                (_norm_name(clean),)).fetchone() is not None
            if not usable or name_taken:
                # Same error either way; a taken name does not burn a
                # valid invite, so the person can retry with another.
                if not usable:
                    self._rate_fail(conn, keys)
                raise AuthError(GENERIC_INVITE_ERROR)
            # Atomic one-time claim: only the first UPDATE wins.
            cur = conn.execute(
                "UPDATE auth_v2_invites SET used_at = ? WHERE id = ?"
                " AND used_at IS NULL AND revoked = 0",
                (now.isoformat(), invite["id"]))
            if cur.rowcount != 1:
                self._rate_fail(conn, keys)
                raise AuthError(GENERIC_INVITE_ERROR)
            cur = conn.execute(
                "INSERT INTO auth_v2_users (name, name_norm, password_hash,"
                " role, status, created_at, password_changed_at)"
                " VALUES (?,?,?,?,'active',?,?)",
                (clean, _norm_name(clean), self._hasher.hash(password),
                 invite["role"], now.isoformat(), now.isoformat()))
            user_id = cur.lastrowid
            conn.execute("UPDATE auth_v2_invites SET used_by = ? WHERE id = ?",
                         (user_id, invite["id"]))
            self._rate_clear(conn, keys)
            row = conn.execute("SELECT * FROM auth_v2_users WHERE id = ?",
                               (user_id,)).fetchone()
            return self._public_user(row)

    # -- login / sessions ----------------------------------------------------

    def _mint_session(self, conn, user_id, ip, user_agent) -> str:
        now = self._now()
        token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
        conn.execute(
            "INSERT INTO auth_v2_sessions (user_id, token_hash, user_agent,"
            " ip_hash, created_at, last_seen_at, absolute_expires_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (user_id, _hash_token(token), (user_agent or "")[:200],
             _hash_token(ip) if ip else "", now.isoformat(),
             now.isoformat(), (now + SESSION_ABSOLUTE).isoformat()))
        return token

    def login(self, name, password, ip="", user_agent="",
              existing_token=None) -> dict:
        now = self._now()
        keys = self._rate_keys("login", ip, _norm_name(name))
        with self._lock, self._conn() as conn:
            if self._rate_locked(conn, keys):
                raise AuthError(GENERIC_LOGIN_ERROR)
            row = conn.execute(
                "SELECT * FROM auth_v2_users WHERE name_norm = ?",
                (_norm_name(name),)).fetchone()
            stored = row["password_hash"] if row else self._dummy_hash
            try:
                self._hasher.verify(stored, password or "")
                password_ok = row is not None
            except VerifyMismatchError:
                password_ok = False
            if not password_ok or row["status"] != "active":
                self._rate_fail(conn, keys)
                raise AuthError(GENERIC_LOGIN_ERROR)
            self._rate_clear(conn, keys)
            if existing_token:  # rotation: the presented session dies
                conn.execute(
                    "UPDATE auth_v2_sessions SET revoked=1"
                    " WHERE token_hash = ?", (_hash_token(existing_token),))
            token = self._mint_session(conn, row["id"], ip, user_agent)
            return {"token": token, "user": self._public_user(row),
                    "absolute_expires_at":
                        (now + SESSION_ABSOLUTE).isoformat()}

    def verify_session(self, token) -> dict | None:
        """DB check on every call — suspend/revoke is instant."""
        if not token:
            return None
        now = self._now()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT s.id AS sid, s.last_seen_at, s.absolute_expires_at,"
                " s.revoked, u.* FROM auth_v2_sessions s"
                " JOIN auth_v2_users u ON u.id = s.user_id"
                " WHERE s.token_hash = ?", (_hash_token(token),)).fetchone()
            if row is None or row["revoked"] or row["status"] != "active":
                return None
            idle_dead = (datetime.fromisoformat(row["last_seen_at"])
                         + SESSION_IDLE <= now)
            absolute_dead = (datetime.fromisoformat(
                row["absolute_expires_at"]) <= now)
            if idle_dead or absolute_dead:
                conn.execute(
                    "UPDATE auth_v2_sessions SET revoked=1 WHERE id = ?",
                    (row["sid"],))
                return None
            if (now - datetime.fromisoformat(row["last_seen_at"])
                    >= timedelta(seconds=30)):
                conn.execute(
                    "UPDATE auth_v2_sessions SET last_seen_at = ?"
                    " WHERE id = ?", (now.isoformat(), row["sid"]))
            user = self._public_user(row)
            user["session_id"] = row["sid"]
            return user

    def logout(self, token):
        if token:
            with self._lock, self._conn() as conn:
                conn.execute(
                    "UPDATE auth_v2_sessions SET revoked=1"
                    " WHERE token_hash = ?", (_hash_token(token),))

    def list_sessions(self, user_id, current_token=None) -> list[dict]:
        now = self._now()
        current_hash = _hash_token(current_token) if current_token else ""
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM auth_v2_sessions WHERE user_id = ?"
                " AND revoked = 0 AND absolute_expires_at > ?"
                " ORDER BY created_at DESC, id DESC",
                (user_id, now.isoformat())).fetchall()
        return [{"id": r["id"], "user_agent": r["user_agent"],
                 "created_at": r["created_at"],
                 "last_seen_at": r["last_seen_at"],
                 "absolute_expires_at": r["absolute_expires_at"],
                 "current": r["token_hash"] == current_hash}
                for r in rows
                if datetime.fromisoformat(r["last_seen_at"])
                + SESSION_IDLE > now]

    def revoke_session(self, actor_id, session_id):
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT s.user_id, u.role AS actor_role"
                " FROM auth_v2_sessions s, auth_v2_users u"
                " WHERE s.id = ? AND u.id = ?",
                (session_id, actor_id)).fetchone()
            if row is None or (row["user_id"] != actor_id
                               and row["actor_role"] != "owner"):
                raise AuthError("session not found")
            conn.execute(
                "UPDATE auth_v2_sessions SET revoked=1 WHERE id = ?",
                (session_id,))

    # -- suspend / users -----------------------------------------------------

    def list_users(self, actor_id) -> list[dict]:
        with self._lock, self._conn() as conn:
            self._require_owner(conn, actor_id)
            rows = conn.execute(
                "SELECT * FROM auth_v2_users ORDER BY id").fetchall()
            return [self._public_user(r) for r in rows]

    def suspend_user(self, actor_id, user_id):
        with self._lock, self._conn() as conn:
            self._require_owner(conn, actor_id)
            row = conn.execute("SELECT role FROM auth_v2_users WHERE id = ?",
                               (user_id,)).fetchone()
            if row is None:
                raise AuthError("user not found")
            if row["role"] == "owner":
                raise AuthError("the owner cannot be suspended")
            conn.execute(
                "UPDATE auth_v2_users SET status='suspended' WHERE id = ?",
                (user_id,))
            conn.execute(
                "UPDATE auth_v2_sessions SET revoked=1 WHERE user_id = ?",
                (user_id,))
            conn.execute(
                "UPDATE auth_v2_reset_tokens SET revoked=1"
                " WHERE user_id = ? AND used_at IS NULL", (user_id,))

    def unsuspend_user(self, actor_id, user_id):
        with self._lock, self._conn() as conn:
            self._require_owner(conn, actor_id)
            cur = conn.execute(
                "UPDATE auth_v2_users SET status='active' WHERE id = ?",
                (user_id,))
            if cur.rowcount != 1:
                raise AuthError("user not found")

    # -- password change / reset ----------------------------------------------

    def _set_password_revoke_all(self, conn, user_id, password):
        now = self._now()
        conn.execute(
            "UPDATE auth_v2_users SET password_hash = ?,"
            " password_changed_at = ? WHERE id = ?",
            (self._hasher.hash(password), now.isoformat(), user_id))
        conn.execute(
            "UPDATE auth_v2_sessions SET revoked=1 WHERE user_id = ?",
            (user_id,))
        conn.execute(
            "UPDATE auth_v2_reset_tokens SET revoked=1"
            " WHERE user_id = ? AND used_at IS NULL", (user_id,))

    def change_password(self, user_id, current_password, new_password):
        if not new_password or len(new_password) < PASSWORD_MIN_LENGTH:
            raise ValidationError(
                f"password must be at least {PASSWORD_MIN_LENGTH} characters")
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM auth_v2_users WHERE id = ?",
                               (user_id,)).fetchone()
            if row is None or row["status"] != "active":
                raise AuthError(GENERIC_LOGIN_ERROR)
            try:
                self._hasher.verify(row["password_hash"],
                                    current_password or "")
            except VerifyMismatchError:
                raise AuthError(GENERIC_LOGIN_ERROR) from None
            self._set_password_revoke_all(conn, user_id, new_password)

    def request_password_reset(self, name) -> dict:
        """Always the same answer. No token leaves through here — the
        owner hands out the link (create_reset_token) or a later mail
        phase delivers it; returning it here would be account takeover
        for anyone who knows a name."""
        return {"ok": True}

    def create_reset_token(self, actor_id, user_id) -> dict:
        now = self._now()
        token = secrets.token_urlsafe(32)
        with self._lock, self._conn() as conn:
            self._require_owner(conn, actor_id)
            if conn.execute("SELECT 1 FROM auth_v2_users WHERE id = ?",
                            (user_id,)).fetchone() is None:
                raise AuthError("user not found")
            conn.execute(
                "UPDATE auth_v2_reset_tokens SET revoked=1"
                " WHERE user_id = ? AND used_at IS NULL", (user_id,))
            conn.execute(
                "INSERT INTO auth_v2_reset_tokens (user_id, token_hash,"
                " created_by, created_at, expires_at) VALUES (?,?,?,?,?)",
                (user_id, _hash_token(token), actor_id, now.isoformat(),
                 (now + RESET_TTL).isoformat()))
        return {"token": token,
                "expires_at": (now + RESET_TTL).isoformat()}

    def reset_password(self, token, new_password, ip=""):
        if not new_password or len(new_password) < PASSWORD_MIN_LENGTH:
            raise ValidationError(
                f"password must be at least {PASSWORD_MIN_LENGTH} characters")
        now = self._now()
        keys = self._rate_keys("reset", ip)
        with self._lock, self._conn() as conn:
            if self._rate_locked(conn, keys):
                raise AuthError(GENERIC_RESET_ERROR)
            row = conn.execute(
                "SELECT * FROM auth_v2_reset_tokens WHERE token_hash = ?",
                (_hash_token(token or ""),)).fetchone()
            usable = (row is not None and not row["revoked"]
                      and row["used_at"] is None
                      and datetime.fromisoformat(row["expires_at"]) > now)
            if not usable:
                self._rate_fail(conn, keys)
                raise AuthError(GENERIC_RESET_ERROR)
            cur = conn.execute(
                "UPDATE auth_v2_reset_tokens SET used_at = ? WHERE id = ?"
                " AND used_at IS NULL AND revoked = 0",
                (now.isoformat(), row["id"]))
            if cur.rowcount != 1:
                self._rate_fail(conn, keys)
                raise AuthError(GENERIC_RESET_ERROR)
            self._set_password_revoke_all(conn, row["user_id"], new_password)
            self._rate_clear(conn, keys)
