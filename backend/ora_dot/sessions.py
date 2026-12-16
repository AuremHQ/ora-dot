"""90-day browser sessions for paired devices (permanent-link Chunk 2).

Chunk 1 gives Dot one stable HTTPS link. This chunk makes coming back
to that link painless and bounded:

- First pairing (single-use code, pairing.py) mints a *session*: a
  random ``ods_`` token, stored as a SHA-256 hash only, handed to the
  phone as an HttpOnly cookie with a 90-day Max-Age.
- The session is server-side, so it can be revoked the moment a device
  is revoked or a session is killed from the device list — the cookie
  alone proves nothing once the row is gone.
- Sliding expiry: using the app inside the last 45 days pushes expiry
  back out to now+90 days (and the middleware re-sets the cookie).
  A hard 1-year absolute cap from creation ends it regardless, so a
  stolen cookie cannot live forever; the phone re-pairs once a year.
- Max 5 active devices (enforced in pairing.claim_pairing_code).
- Brute-force limits on the public claim endpoint: 5 failed codes per
  IP locks that IP out for 15 minutes, and 30 failures
  in an hour from anywhere pauses claiming (backstop against IP
  rotation). Attempts store a hash of the IP, never the address, and
  never the code that was tried.
- Phase 0 (multi-user v2): that limiter is now the generic
  login/invite foundation — ``record_auth_attempt`` /
  ``auth_rate_status`` with separate buckets ("login", "invite",
  "pairing_claim"), so the coming password-login and invite-accept
  doors get the same per-IP lockout + global backstop without a
  second system. Keys are hashed with the bucket name; no raw IP,
  account name, invite token or code is ever stored.

The long-lived device token (``odt_``, header/Bearer) stays for
non-browser clients and is unchanged: revocable, listed, audited.
A phone paired before this chunk holds only the legacy ``od_device``
cookie; the middleware migrates it to a session on first use instead
of logging the phone out (see access.py).

Tables are CREATE TABLE IF NOT EXISTS (version-neutral, like
``preferences``) — no migration number is claimed, so this cannot
collide with a parallel chunk's migration.
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from .database import Database

SESSION_COOKIE = "od_session"
SESSION_PREFIX = "ods_"
SESSION_TTL_DAYS = 90
ABSOLUTE_TTL_DAYS = 365
# Slide when this much (or less) of the session is left.
SLIDE_WHEN_REMAINING_DAYS = 45
MAX_DEVICES = 5

# Brute-force limits on POST /api/pairing/claim.
CLAIM_FAIL_LIMIT_PER_IP = 5
CLAIM_LOCKOUT_SECONDS = 900              # 15 minutes
CLAIM_FAIL_LIMIT_GLOBAL = 30
CLAIM_GLOBAL_WINDOW_SECONDS = 3600       # 1 hour

_SCHEMA = """
CREATE TABLE IF NOT EXISTS device_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id),
    token_hash TEXT NOT NULL UNIQUE,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_device_sessions_device
    ON device_sessions(device_id, revoked);

CREATE TABLE IF NOT EXISTS claim_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_hash TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 0,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_claim_attempts_ip
    ON claim_attempts(ip_hash, ts);
CREATE INDEX IF NOT EXISTS idx_claim_attempts_ts
    ON claim_attempts(ts);

CREATE TABLE IF NOT EXISTS auth_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 0,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_attempts_bucket_key
    ON auth_attempts(bucket, key_hash, ts);
CREATE INDEX IF NOT EXISTS idx_auth_attempts_bucket_ts
    ON auth_attempts(bucket, ts);
"""


def ensure_schema(db: Database) -> None:
    """Create the Chunk 2 tables if missing. Idempotent; also declared
    in database.py's schema so a fresh install has them from boot."""
    for statement in _SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def cookie_kwargs(secure: bool) -> dict:
    """Cookie attributes for the 90-day session cookie.

    ``secure`` is True when the request arrived over HTTPS (the tunnel
    link); on plain-HTTP LAN pairing it must stay False or the browser
    would silently drop the cookie.
    """
    return {
        "max_age": SESSION_TTL_DAYS * 24 * 60 * 60,
        "httponly": True,
        "samesite": "lax",
        "path": "/",
        "secure": secure,
    }


# --- sessions ---------------------------------------------------------------

def create_session(db: Database, device_id: int, user_agent: str = "",
                   now: datetime | None = None) -> dict:
    """Mint a session for a paired device. Plain token returned once."""
    ensure_schema(db)
    device = db.query_one(
        "SELECT id, revoked FROM devices WHERE id = ?", (device_id,))
    if device is None or device["revoked"]:
        return {"ok": False, "error": "device not found or revoked"}
    now = _now(now)
    token = SESSION_PREFIX + secrets.token_urlsafe(32)
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    absolute = now + timedelta(days=ABSOLUTE_TTL_DAYS)
    cur = db.execute(
        "INSERT INTO device_sessions (device_id, token_hash, user_agent,"
        " created_at, last_seen_at, expires_at, absolute_expires_at, revoked)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (device_id, _hash(token), (user_agent or "")[:200],
         now.isoformat(), now.isoformat(), expires.isoformat(),
         absolute.isoformat()),
    )
    return {
        "ok": True,
        "token": token,
        "session": {
            "id": cur.lastrowid,
            "device_id": device_id,
            "expires_at": expires.isoformat(),
            "absolute_expires_at": absolute.isoformat(),
        },
    }


def verify_session(db: Database, token: str,
                   now: datetime | None = None) -> dict | None:
    """The live session behind a cookie token — else None.

    Slides expiry (capped at the absolute limit) when the session is
    inside its last 45 days and reports ``refresh=True`` so the caller
    re-sets the cookie with a fresh 90-day Max-Age.
    """
    if not token or not token.startswith(SESSION_PREFIX):
        return None
    ensure_schema(db)
    now = _now(now)
    wanted = _hash(token)
    rows = db.query(
        "SELECT s.id, s.device_id, s.token_hash, s.expires_at,"
        " s.absolute_expires_at, s.last_seen_at, d.name AS device_name"
        " FROM device_sessions s JOIN devices d ON d.id = s.device_id"
        " WHERE s.revoked = 0 AND d.revoked = 0")
    for row in rows:
        if not hmac.compare_digest(row["token_hash"], wanted):
            continue
        expires = datetime.fromisoformat(row["expires_at"])
        absolute = datetime.fromisoformat(row["absolute_expires_at"])
        if now >= expires or now >= absolute:
            return None
        refresh = False
        if expires - now <= timedelta(days=SLIDE_WHEN_REMAINING_DAYS):
            new_expires = min(now + timedelta(days=SESSION_TTL_DAYS), absolute)
            if new_expires > expires:
                expires = new_expires
                refresh = True
                db.execute(
                    "UPDATE device_sessions SET expires_at = ? WHERE id = ?",
                    (expires.isoformat(), row["id"]))
        last_seen = row["last_seen_at"]
        if (last_seen is None or now - datetime.fromisoformat(last_seen)
                >= timedelta(hours=1)):
            db.execute(
                "UPDATE device_sessions SET last_seen_at = ? WHERE id = ?",
                (now.isoformat(), row["id"]))
        return {
            "session_id": row["id"],
            "device_id": row["device_id"],
            "device_name": row["device_name"],
            "expires_at": expires.isoformat(),
            "absolute_expires_at": absolute.isoformat(),
            "refresh": refresh,
        }
    return None


def revoke_session(db: Database, session_id: int) -> dict:
    ensure_schema(db)
    row = db.query_one(
        "SELECT id, revoked FROM device_sessions WHERE id = ?", (session_id,))
    if row is None:
        return {"ok": False, "error": f"session {session_id} not found"}
    if row["revoked"]:
        return {"ok": False, "error": "session is already revoked"}
    db.execute("UPDATE device_sessions SET revoked = 1 WHERE id = ?",
               (session_id,))
    return {"ok": True, "session": {"id": session_id}}


def revoke_device_sessions(db: Database, device_id: int) -> int:
    """Kill every session of a device (device revoke / logout-all)."""
    ensure_schema(db)
    cur = db.execute(
        "UPDATE device_sessions SET revoked = 1"
        " WHERE device_id = ? AND revoked = 0", (device_id,))
    return cur.rowcount


def list_device_sessions(db: Database) -> list[dict]:
    """Device list with their sessions — names and dates, no secrets.

    This is what the desktop's device list shows: who is paired, when
    each session was last seen, and when it expires, so the owner can
    revoke the right one.
    """
    ensure_schema(db)
    devices = db.query(
        "SELECT id, name, created_at, last_seen_at, revoked FROM devices"
        " ORDER BY id")
    out = []
    for device in devices:
        rows = db.query(
            "SELECT id, user_agent, created_at, last_seen_at, expires_at,"
            " absolute_expires_at, revoked FROM device_sessions"
            " WHERE device_id = ? ORDER BY id", (device["id"],))
        out.append({
            "id": device["id"],
            "name": device["name"],
            "created_at": device["created_at"],
            "last_seen_at": device["last_seen_at"],
            "revoked": bool(device["revoked"]),
            "sessions": [{
                "id": r["id"],
                "user_agent": r["user_agent"],
                "created_at": r["created_at"],
                "last_seen_at": r["last_seen_at"],
                "expires_at": r["expires_at"],
                "absolute_expires_at": r["absolute_expires_at"],
                "revoked": bool(r["revoked"]),
            } for r in rows],
        })
    return out


# --- brute-force limits: login / invite / pairing claim -------------------
#
# One limiter, separate buckets. The pairing claim was first; Phase 0
# generalises it so password login and invite acceptance (multi-user
# v2) inherit the same shape: per-key lockout after a few failures,
# a global backstop against key rotation, success clears the key's
# failures, and only a salted hash of the key is stored.

AUTH_FAIL_LIMIT_PER_KEY = CLAIM_FAIL_LIMIT_PER_IP
AUTH_LOCKOUT_SECONDS = CLAIM_LOCKOUT_SECONDS
AUTH_FAIL_LIMIT_GLOBAL = CLAIM_FAIL_LIMIT_GLOBAL
AUTH_GLOBAL_WINDOW_SECONDS = CLAIM_GLOBAL_WINDOW_SECONDS

# Buckets the app uses. A new auth door adds its bucket here and
# calls record_auth_attempt/auth_rate_status around the check —
# it does not invent its own limiter.
AUTH_BUCKETS = ("login", "invite", "pairing_claim")


def _auth_key_hash(bucket: str, key: str) -> str:
    return _hash(f"auth-attempt:{bucket}:" + (key or "unknown"))


def record_auth_attempt(db: Database, bucket: str, key: str,
                        success: bool,
                        now: datetime | None = None) -> None:
    """Record one auth attempt in ``bucket`` for ``key`` (usually the
    caller IP; an account identifier may be appended by the caller —
    either way only its hash is stored). Success clears the key's
    failures in that bucket, so a fat-fingered try followed by the
    right one never locks the owner out. The secret tried is never
    recorded."""
    ensure_schema(db)
    now = _now(now)
    key_hash = _auth_key_hash(bucket, key)
    if success:
        db.execute(
            "DELETE FROM auth_attempts WHERE bucket = ? AND key_hash = ?"
            " AND success = 0", (bucket, key_hash))
    db.execute(
        "INSERT INTO auth_attempts (bucket, key_hash, success, ts)"
        " VALUES (?, ?, ?, ?)",
        (bucket, key_hash, 1 if success else 0, now.isoformat()))
    # Keep the table small: attempts older than the global window are
    # never consulted again.
    cutoff = (now - timedelta(
        seconds=AUTH_GLOBAL_WINDOW_SECONDS)).isoformat()
    db.execute("DELETE FROM auth_attempts WHERE ts < ?", (cutoff,))


def _retry_after(fail_times: list[datetime], limit: int,
                 lockout_seconds: int, now: datetime) -> int:
    """Seconds until trying is allowed again, given sorted failures."""
    # The failure that tripped the limit is the limit-th newest.
    trip = fail_times[-limit]
    return max(1, int((trip + timedelta(seconds=lockout_seconds)
                       - now).total_seconds()))


def auth_rate_status(db: Database, bucket: str, key: str,
                     now: datetime | None = None) -> dict:
    """May this key try ``bucket`` right now?

    Per key: 5 failures lock it out for 15 minutes from the 5th
    failure. Global backstop: 30 failures in an hour in the bucket,
    from anywhere, pause the bucket until the oldest ages out —
    that can delay the owner too, the honest trade for stopping
    key-rotating guessing; the window is one hour at most.
    """
    ensure_schema(db)
    now = _now(now)

    window_start = (now - timedelta(
        seconds=AUTH_LOCKOUT_SECONDS)).isoformat()
    rows = db.query(
        "SELECT ts FROM auth_attempts WHERE bucket = ? AND key_hash = ?"
        " AND success = 0 AND ts >= ? ORDER BY ts",
        (bucket, _auth_key_hash(bucket, key), window_start))
    fails = [datetime.fromisoformat(r["ts"]) for r in rows]
    if len(fails) >= AUTH_FAIL_LIMIT_PER_KEY:
        return {"allowed": False, "reason": "too many failed attempts",
                "retry_after_seconds": _retry_after(
                    fails, AUTH_FAIL_LIMIT_PER_KEY,
                    AUTH_LOCKOUT_SECONDS, now)}

    global_start = (now - timedelta(
        seconds=AUTH_GLOBAL_WINDOW_SECONDS)).isoformat()
    rows = db.query(
        "SELECT ts FROM auth_attempts WHERE bucket = ? AND success = 0"
        " AND ts >= ? ORDER BY ts", (bucket, global_start))
    fails = [datetime.fromisoformat(r["ts"]) for r in rows]
    if len(fails) >= AUTH_FAIL_LIMIT_GLOBAL:
        return {"allowed": False, "reason": "too many failed attempts",
                "retry_after_seconds": _retry_after(
                    fails, AUTH_FAIL_LIMIT_GLOBAL,
                    AUTH_GLOBAL_WINDOW_SECONDS, now)}

    return {"allowed": True, "retry_after_seconds": 0}


# The pairing claim keeps its original names (routes/tests use them);
# it is the "pairing_claim" bucket of the generic limiter. Rows in
# the old claim_attempts table are not migrated — they only ever
# described the last hour, so the switch costs at most that window
# of claim history, once.
def record_claim_attempt(db: Database, ip: str, success: bool,
                         now: datetime | None = None) -> None:
    record_auth_attempt(db, "pairing_claim", ip, success, now=now)


def claim_rate_status(db: Database, ip: str,
                      now: datetime | None = None) -> dict:
    return auth_rate_status(db, "pairing_claim", ip, now=now)
