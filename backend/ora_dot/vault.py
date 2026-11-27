"""Password Vault (Lane A, Dot v2 UI build).

Saved logins, stored locally only. The rules, from the UI brief and
the v2 spec:

- Passwords are shown MASKED only — dots, never plain text on load,
  and never plain text in an API response, an audit event, or a log.
  There is deliberately no reveal/copy in v1: the brief asks for
  Reveal/Copy/Edit, but v1 ships masked-only and those actions are
  a follow-up (they need an audited owner action; see the report).
- The password is encrypted at rest (Fernet, key in
  <data_dir>/vault.key, mode 0600, generated once). The database
  holds ciphertext only; the key never lives in the database.
- Delete is a live delete, so it needs the v2 double-confirm:
  the API refuses unless the request carries confirm AND
  confirm_again (the route enforces this; this module deletes).

This module does the storage only. Callers write the audit event:
the API routes log kind="vault" (actor "user") with the site as the
target and an empty detail — no password, no password length, no
ciphertext ever reaches the audit log.
"""

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .audit import now_iso
from .database import Database, row_to_dict

_SITE_MAX = 200
_USERNAME_MAX = 200
_PASSWORD_MAX = 512
_KEY_FILE = "vault.key"

# What every response carries instead of a password. Eight dots, the
# same mask the UI brief shows ("dots, never plain text on load").
MASKED = "••••••••"


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def get_key(data_dir: Path) -> bytes:
    """Load the vault key, creating it (0600) on first use.

    A corrupt key file fails loudly instead of being overwritten:
    overwriting it would orphan every saved login with no warning.
    """
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    key_path = data_dir / _KEY_FILE
    if key_path.exists():
        key = key_path.read_bytes().strip()
        try:
            Fernet(key)
        except (ValueError, TypeError) as e:
            raise ValueError(f"vault key file {key_path} is corrupt") from e
        return key
    key = Fernet.generate_key()
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    return key


def _encrypt(data_dir: Path, password: str) -> str:
    return encrypt_secret(data_dir, password)


def _decrypt(data_dir: Path, token: str) -> str:
    """Decrypt one stored value. Internal only — v1 never exposes a
    decrypted password through any return value; this exists so a
    future audited reveal can build on stored logins, and so tests
    can prove the stored value is real ciphertext, not a hash."""
    return decrypt_secret(data_dir, token)


def encrypt_secret(data_dir: Path, plaintext: str) -> str:
    """Encrypt one secret (a password, an OAuth token) for storage.

    Public so connectors (Gmail OAuth tokens, lane G) can reuse the
    vault key instead of inventing their own crypto. The ciphertext
    is what lands in the database; the key stays in vault.key (0600).
    """
    return Fernet(get_key(data_dir)).encrypt(
        plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(data_dir: Path, token: str) -> str:
    """Decrypt one stored secret, in memory only. Callers must never
    return the plaintext in an API response or write it to a log."""
    try:
        return Fernet(get_key(data_dir)).decrypt(
            token.encode("ascii")).decode("utf-8")
    except InvalidToken as e:
        raise ValueError("vault entry cannot be decrypted with this key") from e


def public_login(row: dict) -> dict:
    """The only shape a login ever leaves this module in: no
    password, no ciphertext — the mask only."""
    return {
        "id": row["id"],
        "site": row["site"],
        "username": row["username"],
        "password_masked": MASKED,
        "created_at": row["created_at"],
    }


def _get_row(db: Database, login_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM vault_logins WHERE id = ?", (login_id,))
    return row_to_dict(row) if row is not None else None


def create_login(db: Database, data_dir: Path, site: str,
                 username: str, password: str) -> dict:
    """Save a login. Returns {"ok", "login"} (masked) or an error dict."""
    site = (site or "").strip()
    username = (username or "").strip()
    if not site:
        return _err("site must not be empty")
    if len(site) > _SITE_MAX:
        return _err(f"site must be at most {_SITE_MAX} characters")
    if not username:
        return _err("username must not be empty")
    if len(username) > _USERNAME_MAX:
        return _err(f"username must be at most {_USERNAME_MAX} characters")
    if not isinstance(password, str) or not password:
        return _err("password must not be empty")
    if len(password) > _PASSWORD_MAX:
        return _err(f"password must be at most {_PASSWORD_MAX} characters")
    now = now_iso()
    cur = db.execute(
        "INSERT INTO vault_logins (site, username, password_enc,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (site, username, _encrypt(data_dir, password), now, now),
    )
    return {"ok": True, "login": public_login(_get_row(db, cur.lastrowid))}


def list_logins(db: Database) -> list[dict]:
    """All saved logins, newest first — masked, always."""
    rows = db.query("SELECT * FROM vault_logins ORDER BY id DESC")
    return [public_login(row_to_dict(r)) for r in rows]


def get_login(db: Database, login_id: int) -> dict | None:
    """One login, masked — or None. (No plaintext, no ciphertext.)"""
    row = _get_row(db, login_id)
    return public_login(row) if row is not None else None


def delete_login(db: Database, login_id: int) -> dict:
    """Hard-delete a login. Returns {"ok": True, "login"} (masked) or
    an error dict. The double-confirm is enforced by the API route,
    not here — direct callers are the route and the tests."""
    row = _get_row(db, login_id)
    if row is None:
        return _err(f"login {login_id} not found")
    db.execute("DELETE FROM vault_logins WHERE id = ?", (login_id,))
    return {"ok": True, "login": public_login(row)}
