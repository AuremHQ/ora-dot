"""Owner setup + device pairing (Phase 5).

First-run owner setup: the owner is one row (id = 1) — a name and a
default model, stored locally in SQLite, never sent anywhere. The app
is not "set up" until that row exists; the frontend shows the setup
screen first.

Device pairing: off by default. The owner turns it on from the desktop,
generates a one-time pairing code (8 characters, no look-alikes, 10
minutes, single use), and the desktop shows it as a QR code. The phone
scans the QR, opens the pairing page, claims the code with a device
name, and gets a device token (``odt_`` + random, returned once).
The code and the token are stored as SHA-256 hashes only — the plain
values never touch the database, and the pairing code never touches
the audit log either.

A paired device is the same app: it chats, runs tools, reads memory
and documents, and every action it takes is audited with the actor
``device:<name>`` so the owner can see it came from the phone.

What this module does NOT do: it does not decide who may call what —
that is the access middleware (``access.py``). It only owns the rows.
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from .audit import now_iso
from .database import Database

# One live code at a time, ten minutes, single use. Eight characters
# from an alphabet with no look-alikes (no 0/O, 1/I/L) — short enough
# to type by hand if the QR scan fails, long enough (32^8) that a
# ten-minute guessing window is useless.
CODE_TTL_SECONDS = 600
CODE_LENGTH = 8
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

DEVICE_TOKEN_PREFIX = "odt_"

_NAME_MAX = 100


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


# --- owner -----------------------------------------------------------------

def get_owner(db: Database) -> dict | None:
    row = db.query_one(
        "SELECT id, name, default_model, pairing_enabled, created_at, updated_at"
        " FROM owner WHERE id = 1"
    )
    if row is None:
        return None
    owner = dict(row)
    owner["pairing_enabled"] = bool(owner["pairing_enabled"])
    return owner


def setup_owner(db: Database, name: str, default_model: str) -> dict:
    """Create the owner row. Fails if the owner already exists."""
    name = (name or "").strip()
    default_model = (default_model or "").strip()
    if not name:
        return {"ok": False, "error": "owner name is required"}
    if len(name) > _NAME_MAX:
        return {"ok": False, "error": "owner name is too long"}
    if not default_model:
        return {"ok": False, "error": "default model is required"}
    if get_owner(db) is not None:
        return {"ok": False, "error": "owner is already set up"}
    now = now_iso()
    db.execute(
        "INSERT INTO owner (id, name, default_model, pairing_enabled,"
        " created_at, updated_at) VALUES (1, ?, ?, 0, ?, ?)",
        (name, default_model, now, now),
    )
    return {"ok": True, "owner": get_owner(db)}


def update_owner(
    db: Database, name: str | None = None, default_model: str | None = None,
) -> dict:
    """Change the owner name and/or default model. Fails if not set up."""
    owner = get_owner(db)
    if owner is None:
        return {"ok": False, "error": "owner is not set up yet"}
    new_name = owner["name"] if name is None else name.strip()
    new_model = owner["default_model"] if default_model is None else default_model.strip()
    if not new_name:
        return {"ok": False, "error": "owner name is required"}
    if len(new_name) > _NAME_MAX:
        return {"ok": False, "error": "owner name is too long"}
    if not new_model:
        return {"ok": False, "error": "default model is required"}
    db.execute(
        "UPDATE owner SET name = ?, default_model = ?, updated_at = ? WHERE id = 1",
        (new_name, new_model, now_iso()),
    )
    return {"ok": True, "owner": get_owner(db)}


def set_pairing_enabled(db: Database, enabled: bool) -> dict:
    """Turn device pairing on or off. Fails if the owner is not set up."""
    if get_owner(db) is None:
        return {"ok": False, "error": "owner is not set up yet"}
    db.execute(
        "UPDATE owner SET pairing_enabled = ?, updated_at = ? WHERE id = 1",
        (1 if enabled else 0, now_iso()),
    )
    return {"ok": True, "owner": get_owner(db)}


# --- pairing codes ---------------------------------------------------------

def _new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _code_expiry() -> str:
    return (datetime.now(UTC) + timedelta(seconds=CODE_TTL_SECONDS)).isoformat()


def _is_expired(expires_at: str) -> bool:
    return _parse_iso(expires_at) <= datetime.now(UTC)


def create_pairing_code(db: Database) -> dict:
    """Create the one live pairing code. Requires pairing enabled.

    Any previous unused code is thrown away first — one live code at a
    time, so the QR on the desktop is always the code that works.
    The plain code is returned once, to show in the QR. It is never
    stored and never logged.
    """
    owner = get_owner(db)
    if owner is None:
        return {"ok": False, "error": "owner is not set up yet"}
    if not owner["pairing_enabled"]:
        return {"ok": False, "error": "pairing is turned off"}
    db.execute("DELETE FROM pairing_codes WHERE used = 0")
    code = _new_code()
    now = now_iso()
    db.execute(
        "INSERT INTO pairing_codes (code_hash, created_at, expires_at, used)"
        " VALUES (?, ?, ?, 0)",
        (_hash(code), now, _code_expiry()),
    )
    return {"ok": True, "code": code, "expires_at": _code_expiry_for(code, db)}


def _code_expiry_for(code: str, db: Database) -> str:
    row = db.query_one(
        "SELECT expires_at FROM pairing_codes WHERE code_hash = ?", (_hash(code),)
    )
    return row["expires_at"] if row else ""


def _active_code_row(db: Database) -> dict | None:
    """The one unused code, if it is still in date — else None."""
    row = db.query_one(
        "SELECT id, code_hash, expires_at FROM pairing_codes"
        " WHERE used = 0 ORDER BY id DESC LIMIT 1"
    )
    if row is None:
        return None
    if _is_expired(row["expires_at"]):
        return None
    return dict(row)


def pairing_code_active(db: Database) -> bool:
    return _active_code_row(db) is not None


# --- devices ---------------------------------------------------------------

def _new_device_token() -> str:
    return DEVICE_TOKEN_PREFIX + secrets.token_urlsafe(32)


def claim_pairing_code(db: Database, code: str, device_name: str) -> dict:
    """Trade a live pairing code for a device token.

    The code is single-use: it is marked used before the device row is
    written, so a replayed claim fails. The plain token is returned
    once — the caller shows it to the phone, and the phone stores it.
    """
    owner = get_owner(db)
    if owner is None:
        return {"ok": False, "error": "owner is not set up yet"}
    if not owner["pairing_enabled"]:
        return {"ok": False, "error": "pairing is turned off"}
    device_name = (device_name or "").strip()
    if not device_name:
        return {"ok": False, "error": "device name is required"}
    if len(device_name) > _NAME_MAX:
        return {"ok": False, "error": "device name is too long"}
    code = (code or "").strip().upper()
    row = db.query_one(
        "SELECT id, expires_at, used FROM pairing_codes WHERE code_hash = ?",
        (_hash(code),),
    )
    # One generic error for unknown / used / expired: the claim
    # endpoint is public, so it must not tell a guesser which part
    # failed (Chunk 2 brute-force limits live in sessions.py).
    if row is None or row["used"] or _is_expired(row["expires_at"]):
        return {"ok": False, "error": "invalid or expired pairing code"}
    # Chunk 2: at most 5 active devices. Checked before the code is
    # consumed, so revoking a device makes the same code work again.
    from .sessions import MAX_DEVICES
    active = db.query_one(
        "SELECT COUNT(*) AS n FROM devices WHERE revoked = 0")["n"]
    if active >= MAX_DEVICES:
        return {"ok": False, "error":
                f"device limit reached ({MAX_DEVICES}) — "
                "revoke a device on this computer first"}
    token = _new_device_token()
    now = now_iso()
    db.execute(
        "UPDATE pairing_codes SET used = 1, used_by_device_id = NULL WHERE id = ?",
        (row["id"],),
    )
    cur = db.execute(
        "INSERT INTO devices (name, token_hash, created_at, last_seen_at, revoked)"
        " VALUES (?, ?, ?, NULL, 0)",
        (device_name, _hash(token), now),
    )
    device_id = cur.lastrowid
    db.execute(
        "UPDATE pairing_codes SET used_by_device_id = ? WHERE id = ?",
        (device_id, row["id"]),
    )
    return {
        "ok": True,
        "device": {"id": device_id, "name": device_name},
        "token": token,
    }


def verify_device_token(db: Database, token: str) -> dict | None:
    """The token for a live, unrevoked device — else None.

    Compares hashes in constant time. A revoked device's token stops
    working the moment it is revoked.
    """
    if not token or not token.startswith(DEVICE_TOKEN_PREFIX):
        return None
    wanted = _hash(token)
    rows = db.query(
        "SELECT id, name, token_hash, created_at, last_seen_at, revoked"
        " FROM devices WHERE revoked = 0"
    )
    for row in rows:
        if hmac.compare_digest(row["token_hash"], wanted):
            device = dict(row)
            device["revoked"] = bool(device["revoked"])
            return device
    return None


def touch_device(db: Database, device_id: int) -> None:
    """Record that a device was seen — at most once a minute, and
    silently: last-seen is bookkeeping, not an audit event."""
    row = db.query_one(
        "SELECT last_seen_at FROM devices WHERE id = ?", (device_id,)
    )
    if row is None:
        return
    last = row["last_seen_at"]
    if last is not None:
        try:
            if (datetime.now(UTC) - _parse_iso(last)).total_seconds() < 60:
                return
        except ValueError:
            pass
    db.execute(
        "UPDATE devices SET last_seen_at = ? WHERE id = ?",
        (now_iso(), device_id),
    )


def list_devices(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT id, name, created_at, last_seen_at, revoked FROM devices"
        " ORDER BY id"
    )
    devices = []
    for row in rows:
        device = dict(row)
        device["revoked"] = bool(device["revoked"])
        devices.append(device)
    return devices


def revoke_device(db: Database, device_id: int) -> dict:
    row = db.query_one("SELECT id, name, revoked FROM devices WHERE id = ?", (device_id,))
    if row is None:
        return {"ok": False, "error": f"device {device_id} not found"}
    if row["revoked"]:
        return {"ok": False, "error": "device is already revoked"}
    db.execute("UPDATE devices SET revoked = 1 WHERE id = ?", (device_id,))
    # Chunk 2: its browser sessions die with it, at once.
    from . import sessions
    sessions.revoke_device_sessions(db, device_id)
    return {"ok": True, "device": {"id": row["id"], "name": row["name"]}}


def pairing_status(db: Database) -> dict:
    owner = get_owner(db)
    return {
        "setup_done": owner is not None,
        "pairing_enabled": bool(owner and owner["pairing_enabled"]),
        "code_active": pairing_code_active(db) if owner else False,
        "devices": len(list_devices(db)),
    }


# --- the pairing page ------------------------------------------------------
# A small self-contained page (no React build needed): the phone opens
# it from the QR, types a device name, claims the code, and gets
# paired. After a successful claim it sends the phone to the app.
# The token is set as a cookie by the claim endpoint, so the phone's
# browser sends it on every later request by itself.

PAIRING_PAGE_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pair with ORA dot</title>
<style>
body{font-family:sans-serif;max-width:480px;margin:60px auto;padding:0 16px;color:#222}
h1{font-size:22px}input,button{font-size:16px;padding:10px;width:100%;box-sizing:border-box;margin:6px 0}
button{background:#222;color:#fff;border:0;cursor:pointer}
#msg{margin-top:12px;white-space:pre-wrap}
.ok{color:#0a6b2d}.err{color:#a00}
</style></head><body>
<h1>Pair this device with ORA dot</h1>
<p>This phone will control the ORA dot app on the owner's computer.
Pairing is a one-time step — the code works once and expires in
10 minutes.</p>
<form id="f">
<label>Pairing code<br><input id="code" autocomplete="one-time-code" required></label>
<label>Device name<br><input id="name" placeholder="e.g. Teji's phone" required></label>
<button type="submit">Pair this device</button>
</form>
<p id="msg"></p>
<script>
const q = new URLSearchParams(location.search);
if (q.get("code")) document.getElementById("code").value = q.get("code");
document.getElementById("f").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = document.getElementById("msg");
  msg.textContent = "Pairing…"; msg.className = "";
  const r = await fetch("/api/pairing/claim", {method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({code: document.getElementById("code").value,
      device_name: document.getElementById("name").value})});
  const d = await r.json();
  if (d.ok) {
    msg.textContent = "Paired as " + d.device.name + ". Opening the app…";
    msg.className = "ok";
    setTimeout(() => { location.href = "/"; }, 800);
  } else {
    msg.textContent = "Could not pair: " + (d.error || "unknown error");
    msg.className = "err";
  }
});
</script></body></html>"""
