"""Password Vault (Lane A, Dot v2 UI build).

Saved logins, stored locally only. The rules, from the UI brief and
the v2 spec:

- Passwords are shown MASKED only — dots, never plain text on load,
  and never plain text in an API response, an audit event, or a log.
  There is deliberately no reveal/copy in v1: the brief asks for
  Reveal/Copy/Edit, but v1 ships masked-only and those actions are
  a follow-up (they need an audited owner action; see the report).
- The password is encrypted at rest (Fernet, key in
  <data_dir>/vault.key, mode 0600, generated once). On Windows the
  key file is additionally wrapped with Windows DPAPI, bound to the
  Windows user account (G39, see dpapi.py) — a copied key file is
  useless off that account. The database holds ciphertext only;
  the key never lives in the database.
- Delete is a live delete, so it needs the v2 double-confirm:
  the API refuses unless the request carries confirm AND
  confirm_again (the route enforces this; this module deletes).

TOTP + secure notes (Dot v2, lane F, item 13.10) live here too, on
the same key and the same rules:
- A TOTP entry stores the authenticator secret encrypted with the
  vault key; no route ever returns the secret — only the current
  6-digit code (computed server-side, RFC 6238, 30-second step) and
  the seconds until it changes. The code is the point of the entry,
  like an authenticator app; the secret never leaves the PC.
- A secure note stores its body encrypted; listings carry the title
  only, and the body is returned only by an explicit get (which the
  route gates behind the vault unlock when hello_vault is on).
- Deleting a TOTP entry or a note is a live delete: double-confirm,
  enforced by the route.

This module does the storage only. Callers write the audit event:
the API routes log kind="vault" (actor "user") with the site as the
target and an empty detail — no password, no password length, no
ciphertext ever reaches the audit log.

T11 Secrets (Dec 1): the Secrets sidebar section is the front-end
over this same store — no second store. An "account" is a vault
login read as platform / id / masked password (platform = the site
with a trailing ".com" stripped: "github.com" -> "github",
"instagram.com" -> "instagram"); see list_accounts. Edit rewrites
one login (edit_login); a credential collected by a chat card is
saved by save_card_credential (create-new-then-delete-old, so a
re-save rotates the secret instead of duplicating the row).
"""

import base64
import binascii
import hashlib
import hmac
import math
import os
import sqlite3
import struct
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import dpapi, service_catalog
from .audit import now_iso
from .database import Database, row_to_dict

_SITE_MAX = 200
_USERNAME_MAX = 200
_PASSWORD_MAX = 512
_KEY_FILE = "vault.key"
_TOTP_SECRET_MAX = 256
_NOTE_TITLE_MAX = 200
_NOTE_BODY_MAX = 100_000
_TOTP_STEP = 30
_TOTP_DIGITS = 6

# What every response carries instead of a password. Eight dots, the
# same mask the UI brief shows ("dots, never plain text on load").
MASKED = "••••••••"

# Windows: os.open without O_BINARY is TEXT mode — every LF byte
# written becomes CRLF. That is exactly how vault.key got its
# "DOT-DPAPI-v1\r\n" header (and a blob LF byte would corrupt the
# DPAPI blob itself). Key files are binary; always write binary.
_O_BINARY = getattr(os, "O_BINARY", 0)


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _write_key_file(key_path: Path, key: bytes) -> None:
    """Write a new key file (0600, O_EXCL). On Windows the key is
    DPAPI-wrapped first when DPAPI is available; a failed wrap falls
    back to the plaintext file so the vault still works — the Hello
    gate is the primary control, DPAPI is defense in depth."""
    data = key
    if dpapi.is_available():
        try:
            data = dpapi.protect(key)
        except dpapi.DPAPIError:
            data = key
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _try_wrap_key_file(key_path: Path, key: bytes) -> None:
    """G39 migration: wrap a legacy plaintext key file with DPAPI in
    place (temp file + atomic replace). A failed wrap leaves the
    plaintext file untouched and the vault working."""
    try:
        wrapped = dpapi.protect(key)
    except dpapi.DPAPIError:
        return
    tmp = key_path.with_name(key_path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_BINARY, 0o600)
    try:
        os.write(fd, wrapped)
    finally:
        os.close(fd)
    os.replace(tmp, key_path)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass


def _rewrite_key_file(key_path: Path, data: bytes) -> None:
    """Atomically replace the key file with the same key in
    canonical form (temp file + replace). Best-effort: a failed
    rewrite leaves the working file untouched."""
    tmp = key_path.with_name(key_path.name + ".tmp")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_BINARY, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, key_path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def vault_key_wrapped(data_dir: Path) -> bool:
    """Is the key file on disk currently DPAPI-wrapped? False when
    there is no key file yet, or when DPAPI is not in use."""
    try:
        return dpapi.is_wrapped((Path(data_dir) / _KEY_FILE).read_bytes())
    except OSError:
        return False


def get_key(data_dir: Path) -> bytes:
    """Load the vault key, creating it (0600) on first use.

    On Windows the file holds a DPAPI-wrapped key (MAGIC + blob);
    it is unprotected in memory on load, and only unprotects for
    the Windows user that created it. A legacy plaintext key file
    is migrated to the wrapped form on first load when DPAPI is
    available. A corrupt key file — or one DPAPI cannot unlock
    (wrong user / wrong machine) — fails loudly instead of being
    overwritten: overwriting it would orphan every saved login
    with no warning.

    Note: the raw bytes are never stripped before the wrap check —
    a DPAPI blob is binary and may legitimately end in a whitespace
    byte. Only the legacy plaintext path strips.
    """
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    key_path = data_dir / _KEY_FILE
    if key_path.exists():
        raw = key_path.read_bytes()
        if dpapi.is_wrapped(raw):
            try:
                key = dpapi.unprotect(raw)
            except dpapi.DPAPIError as e:
                raise ValueError(
                    f"vault key file {key_path} cannot be unlocked "
                    f"with Windows DPAPI: {e}") from e
        else:
            key = raw.strip()
        try:
            Fernet(key)
        except (ValueError, TypeError) as e:
            raise ValueError(f"vault key file {key_path} is corrupt") from e
        # Migrate only a VALID key: a corrupt file must stay exactly
        # as it is, so the owner can still inspect or restore it.
        if not dpapi.is_wrapped(raw) and dpapi.is_available():
            _try_wrap_key_file(key_path, key)
        elif dpapi.canonical(raw) != raw:
            # CRLF-damaged magic header (text copy), blob valid and
            # just unprotected above: heal the file back to the
            # canonical LF magic so the damage does not linger.
            _rewrite_key_file(key_path, dpapi.canonical(raw))
        return key
    key = Fernet.generate_key()
    _write_key_file(key_path, key)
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


def _must(row: dict | None) -> dict:
    """A row that was just written must be there; never hand None on."""
    if row is None:
        raise LookupError("vault row vanished right after write")
    return row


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
    return {"ok": True, "login": public_login(_must(_get_row(db, cur.lastrowid)))}


def login_secret(db: Database, data_dir: Path,
                 login_id: int) -> tuple[str, str, str] | None:
    """(site, username, secret) for one login, or None. The secret is
    returned IN MEMORY ONLY, to the one caller that tests it against
    its service (credential_check) — never into a response or a log."""
    row = _get_row(db, login_id)
    if row is None:
        return None
    try:
        secret = _decrypt(data_dir, row["password_enc"])
    except (ValueError, KeyError, TypeError):
        return None
    return row["site"], row["username"], secret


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


def edit_login(db: Database, data_dir: Path, login_id: int,
               site: str | None = None, username: str | None = None,
               password: str | None = None) -> dict:
    """Edit one stored login (T11 Secrets). Any of site / username /
    password may change; a field left as None keeps its old value.
    A new password is re-encrypted — the old ciphertext is replaced,
    so the old value stops working the moment the edit lands.
    Returns {"ok", "login"} (masked) or an error dict; a failed edit
    leaves the stored row exactly as it was."""
    row = _get_row(db, login_id)
    if row is None:
        return _err(f"login {login_id} not found")
    new_site = row["site"] if site is None else (site or "").strip()
    new_user = row["username"] if username is None else (
        username or "").strip()
    if site is not None and not new_site:
        return _err("site must not be empty")
    if len(new_site) > _SITE_MAX:
        return _err(f"site must be at most {_SITE_MAX} characters")
    if username is not None and not new_user:
        return _err("username must not be empty")
    if len(new_user) > _USERNAME_MAX:
        return _err(f"username must be at most {_USERNAME_MAX} characters")
    if password is not None:
        if not isinstance(password, str) or not password:
            return _err("password must not be empty")
        if len(password) > _PASSWORD_MAX:
            return _err(
                f"password must be at most {_PASSWORD_MAX} characters")
    if site is None and username is None and password is None:
        return _err("nothing to change — give a site, username, "
                    "or password")
    new_enc = (row["password_enc"] if password is None
               else _encrypt(data_dir, password))
    db.execute(
        "UPDATE vault_logins SET site = ?, username = ?, "
        "password_enc = ?, updated_at = ? WHERE id = ?",
        (new_site, new_user, new_enc, now_iso(), login_id),
    )
    return {"ok": True, "login": public_login(_must(_get_row(db, login_id)))}


# --- Secrets accounts view (T11) ------------------------------------------
# An account is a vault login read as platform / id / masked
# password. No new type, no second store: platform is the site with
# a trailing ".com" stripped ("github.com" -> "github",
# "instagram.com" -> "instagram"); the id is the username; the
# password is MASKED, always.


def _platform_from_site(site: str) -> str:
    host = (site or "").strip().lower()
    return host.removesuffix(".com")


def account_view(row: dict) -> dict:
    """One vault login as a Secrets account row: platform / id /
    masked password — never a value, never ciphertext."""
    return {
        "id": row["id"],
        "platform": _platform_from_site(row["site"]),
        "account_id": row["username"],
        "site": row["site"],
        "password_masked": MASKED,
        "created_at": row["created_at"],
    }


def list_accounts(db: Database) -> list[dict]:
    """All saved logins as Secrets accounts, newest first — masked."""
    rows = db.query("SELECT * FROM vault_logins ORDER BY id DESC")
    return [account_view(row_to_dict(r)) for r in rows]


def _card_site(platform: str) -> str:
    """The vault site for a card-save platform: a bare name
    ("instagram") becomes "<name>.com"; a full host ("github.com",
    "login.example.com") is used as-is, lower-cased."""
    platform = (platform or "").strip().lower()
    if not platform:
        return ""
    known = service_catalog.site_for(platform)
    if known:
        return known
    if "." in platform:
        return platform
    return f"{platform}.com"


def _match_username(stored: str | None, wanted: str) -> bool:
    """One account id in any form: whitespace/case-insensitive, and
    a leading "@" optional on either side (DO-FIRST, T9-wire fix
    re-review: "@testhandle" ≡ "testhandle" — a re-add in the other
    form must rotate the stored credential, not leave two rows)."""
    return ((stored or "").strip().lower().lstrip("@")
            == (wanted or "").strip().lower().lstrip("@"))


def save_card_credential(db: Database, data_dir: Path, platform: str,
                         account_id: str, credential: str) -> dict:
    """Save a credential collected by a chat card into Secrets (T11).
    The value goes straight to the vault write and appears nowhere
    else — the returned account is masked only. Re-saving an account
    rotates it: the new login is created FIRST, then older rows for
    the same account (any "@" form) are deleted, so a failed create
    leaves the old credential working. Fail closed: bad input stores
    nothing anywhere."""
    site = _card_site(platform)
    account_id = (account_id or "").strip()
    if not site:
        return _err("platform must not be empty")
    if not account_id:
        return _err("account_id must not be empty")
    if len(account_id) > _USERNAME_MAX:
        return _err(
            f"account_id must be at most {_USERNAME_MAX} characters")
    if not isinstance(credential, str) or not credential:
        return _err("credential must not be empty")
    if len(credential) > _PASSWORD_MAX:
        return _err(
            f"credential must be at most {_PASSWORD_MAX} characters")
    try:
        created = create_login(db, data_dir, site, account_id, credential)
    except ValueError:
        # Corrupt / DPAPI-locked vault key: a clear refusal, never a
        # 500 the card can only show as "Could not save. Try again."
        # The key file itself is left untouched for restore.
        return _err(
            "vault key file is corrupt or locked — token not saved. "
            "Restore vault.key from a backup, then try again.")
    except sqlite3.Error:
        # DB locked / disk full / table missing: bhi saaf jawab,
        # 500 nahi — card asli wajah dikha sake.
        return _err(
            "database is locked or unavailable — token not saved. "
            "Wait a few seconds and try again.")
    except OSError:
        return _err(
            "vault file could not be written on this PC — token not "
            "saved. Check the data folder is writable, then try again.")
    if not created.get("ok"):
        return created
    new_id = (created.get("login") or {}).get("id")
    if new_id is not None:
        try:
            _delete_matching_logins(db, site, account_id, except_id=new_id)
        except (sqlite3.Error, OSError):
            # Naya token save ho chuka hai; purani row saaf karna
            # best-effort hai — iski nakami par "nahi hua" jhooth hoga.
            pass
    return {"ok": True,
            "account": account_view(_must(_get_row(db, new_id)))}


def _delete_matching_logins(db: Database, site: str, account_id: str,
                            except_id: int | None = None) -> int:
    """Delete vault logins for one site + account id (any "@" form).
    Returns how many were deleted. ``except_id`` keeps one row
    (rotation: the login just created)."""
    rows = db.query(
        "SELECT * FROM vault_logins WHERE site = ?", (site,))
    deleted = 0
    for row in rows:
        row = row_to_dict(row)
        if not _match_username(row.get("username"), account_id):
            continue
        if except_id is not None and row["id"] == except_id:
            continue
        db.execute("DELETE FROM vault_logins WHERE id = ?", (row["id"],))
        deleted += 1
    return deleted


# --- GitHub PAT (T5-write, dot-gaps gap 5a) -------------------------------
# The fine-grained PAT Teji creates from his personal GitHub account
# is stored as a vault login: site "github.com", username his GitHub
# username, password the PAT (Fernet-encrypted at rest, like every
# other vault login). Teji saves it there himself (Secrets UI, T11);
# the write tool reads it here at call time, never from config/env,
# never from code. The plaintext is returned in memory only, to the
# one caller that sends it as a Bearer header — it is never logged,
# audited, or returned in any result.

GITHUB_TOKEN_SITE = "github.com"


def get_github_token(db: Database, data_dir: Path) -> str | None:
    """The stored GitHub PAT, or None when no github.com login
    exists (or its ciphertext cannot be decrypted with this key).
    Newest login for the site wins. Fail closed: a missing or
    unreadable token is None, never an exception, never a guess."""
    row = db.query_one(
        "SELECT * FROM vault_logins WHERE site = ? "
        "ORDER BY id DESC LIMIT 1", (GITHUB_TOKEN_SITE,))
    if row is None:
        return None
    try:
        token = _decrypt(data_dir, row_to_dict(row)["password_enc"])
    except (ValueError, KeyError, TypeError):
        return None
    return token.strip() or None


# --- Social account credentials (T9-wire, dot-gaps gap 10) --------------
# A social account's access token is stored as a vault login, the
# same shape as the GitHub PAT above: site "<platform>.com",
# username the account id, password the token (Fernet-encrypted at
# rest, like every other vault login). Teji adds it himself (the
# social accounts API route); the post/read tools read it here at
# call time, never from config/env, never from code. The plaintext
# is returned in memory only, to the one caller that sends it as a
# Bearer header — it is never logged, audited, or returned in any
# result.

def social_site(platform: str) -> str:
    """The vault site for a platform's credentials."""
    return f"{(platform or '').strip().lower()}.com"


def get_social_token(db: Database, data_dir: Path, platform: str,
                     account_id: str) -> str | None:
    """The stored access token for one social account, or None when
    no login exists for it (or its ciphertext cannot be decrypted
    with this key). Newest login for the site + account wins; the
    match is case-insensitive on the account id, "@" optional on
    either side. Fail closed: a missing or unreadable token is None,
    never an exception, never a guess."""
    site = social_site(platform)
    rows = db.query(
        "SELECT * FROM vault_logins WHERE site = ? ORDER BY id DESC",
        (site,))
    wanted = (account_id or "").strip().lower()
    for row in rows:
        row = row_to_dict(row)
        if not _match_username(row.get("username"), wanted):
            continue
        try:
            token = _decrypt(data_dir, row["password_enc"])
        except (ValueError, KeyError, TypeError):
            return None
        return token.strip() or None
    return None


def delete_social_token(db: Database, platform: str,
                        account_id: str, except_id: int | None = None
                        ) -> int:
    """Delete every vault login for one social account (site +
    account id, case-insensitive, "@" optional on either side —
    DO-FIRST, T9-wire fix re-review). Returns how many were deleted.
    ``except_id`` keeps one login row (rotation: the new login
    just created — only the old ones are deleted)."""
    site = social_site(platform)
    rows = db.query(
        "SELECT * FROM vault_logins WHERE site = ?", (site,))
    wanted = (account_id or "").strip().lower()
    deleted = 0
    for row in rows:
        row = row_to_dict(row)
        if not _match_username(row.get("username"), wanted):
            continue
        if except_id is not None and row["id"] == except_id:
            continue
        db.execute("DELETE FROM vault_logins WHERE id = ?", (row["id"],))
        deleted += 1
    return deleted


# --- TOTP (authenticator codes) --------------------------------------------

def _normalise_totp_secret(secret: str) -> str | None:
    """A base32 TOTP secret, spaces stripped, upper-cased — or None
    when it is not valid base32. The secret is what the user copies
    from the site's 2FA setup (the text under the QR code)."""
    if not isinstance(secret, str):
        return None
    cleaned = "".join(secret.split()).upper()
    if not cleaned or len(cleaned) > _TOTP_SECRET_MAX:
        return None
    try:
        base64.b32decode(cleaned, casefold=True)
    except (binascii.Error, ValueError):
        return None
    return cleaned


def compute_totp(secret_b32: str, at: float | None = None) -> dict:
    """The current RFC 6238 code for a base32 secret: 6 digits,
    SHA-1, 30-second step. ``at`` is a Unix time (tests only) — the
    live path always uses now. Returns {"code", "seconds_remaining",
    "step"}; the code is a string so a leading zero survives."""
    now = time.time() if at is None else float(at)
    key = base64.b32decode(secret_b32, casefold=True)
    counter = int(now // _TOTP_STEP)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset:offset + 4])[0]
                & 0x7FFFFFFF) % (10 ** _TOTP_DIGITS)
    return {
        "code": str(code_int).zfill(_TOTP_DIGITS),
        "seconds_remaining": max(1, math.ceil(_TOTP_STEP - (now % _TOTP_STEP))),
        "step": _TOTP_STEP,
    }


def public_totp(row: dict) -> dict:
    """A TOTP entry as it ever leaves this module: no secret, no
    ciphertext — site + username + time only."""
    return {
        "id": row["id"],
        "site": row["site"],
        "username": row["username"],
        "created_at": row["created_at"],
    }


def _get_totp_row(db: Database, totp_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM vault_totp WHERE id = ?", (totp_id,))
    return row_to_dict(row) if row is not None else None


def create_totp(db: Database, data_dir: Path, site: str,
                username: str, secret: str) -> dict:
    """Save a TOTP entry. Returns {"ok", "totp"} (no secret) or an
    error dict. The secret is validated as base32 before anything
    is stored."""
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
    cleaned = _normalise_totp_secret(secret)
    if cleaned is None:
        return _err("secret must be a valid base32 TOTP secret "
                    "(the text under the site's QR code)")
    now = now_iso()
    cur = db.execute(
        "INSERT INTO vault_totp (site, username, secret_enc, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (site, username, _encrypt(data_dir, cleaned), now, now),
    )
    return {"ok": True, "totp": public_totp(_must(_get_totp_row(db, cur.lastrowid)))}


def list_totp(db: Database) -> list[dict]:
    """All TOTP entries, newest first — no secrets, ever."""
    rows = db.query("SELECT * FROM vault_totp ORDER BY id DESC")
    return [public_totp(row_to_dict(r)) for r in rows]


def get_totp(db: Database, totp_id: int) -> dict | None:
    """One TOTP entry, no secret — or None."""
    row = _get_totp_row(db, totp_id)
    return public_totp(row) if row is not None else None


def totp_code(db: Database, data_dir: Path, totp_id: int,
              at: float | None = None) -> dict:
    """The current 6-digit code for an entry, plus the seconds until
    it changes. The secret is decrypted in memory only, for this one
    computation — it is never returned, logged, or audited."""
    row = _get_totp_row(db, totp_id)
    if row is None:
        return _err(f"totp entry {totp_id} not found")
    try:
        secret = _decrypt(data_dir, row["secret_enc"])
    except ValueError as e:
        return _err(str(e))
    out = compute_totp(secret, at=at)
    out["totp"] = public_totp(row)
    return {"ok": True, **out}


def delete_totp(db: Database, totp_id: int) -> dict:
    """Hard-delete a TOTP entry. Double-confirm enforced by the
    route, not here."""
    row = _get_totp_row(db, totp_id)
    if row is None:
        return _err(f"totp entry {totp_id} not found")
    db.execute("DELETE FROM vault_totp WHERE id = ?", (totp_id,))
    return {"ok": True, "totp": public_totp(row)}


# --- Secure notes ------------------------------------------------------------

def public_note(row: dict, include_body: bool = False) -> dict:
    """A secure note as it leaves this module. Listings never
    include the body — only an explicit get does."""
    out = {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"],
    }
    if include_body:
        out["body"] = row.get("_body", "")
    return out


def _get_note_row(db: Database, note_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM vault_notes WHERE id = ?", (note_id,))
    return row_to_dict(row) if row is not None else None


def create_note(db: Database, data_dir: Path, title: str,
                body: str) -> dict:
    """Save a secure note (body encrypted with the vault key).
    Returns {"ok", "note"} (title only) or an error dict."""
    title = (title or "").strip()
    if not title:
        return _err("title must not be empty")
    if len(title) > _NOTE_TITLE_MAX:
        return _err(f"title must be at most {_NOTE_TITLE_MAX} characters")
    if not isinstance(body, str) or not body:
        return _err("body must not be empty")
    if len(body) > _NOTE_BODY_MAX:
        return _err(f"body must be at most {_NOTE_BODY_MAX} characters")
    now = now_iso()
    cur = db.execute(
        "INSERT INTO vault_notes (title, body_enc, created_at, "
        "updated_at) VALUES (?, ?, ?, ?)",
        (title, _encrypt(data_dir, body), now, now),
    )
    return {"ok": True, "note": public_note(_must(_get_note_row(db, cur.lastrowid)))}


def list_notes(db: Database) -> list[dict]:
    """All secure notes, newest first — titles only, never bodies."""
    rows = db.query("SELECT * FROM vault_notes ORDER BY id DESC")
    return [public_note(row_to_dict(r)) for r in rows]


def get_note(db: Database, data_dir: Path, note_id: int) -> dict | None:
    """One secure note WITH its body decrypted — or None. The route
    gates this behind the vault unlock when hello_vault is on."""
    row = _get_note_row(db, note_id)
    if row is None:
        return None
    try:
        row["_body"] = _decrypt(data_dir, row["body_enc"])
    except ValueError:
        return None
    return public_note(row, include_body=True)


def delete_note(db: Database, note_id: int) -> dict:
    """Hard-delete a secure note. Double-confirm enforced by the
    route, not here."""
    row = _get_note_row(db, note_id)
    if row is None:
        return _err(f"note {note_id} not found")
    db.execute("DELETE FROM vault_notes WHERE id = ?", (note_id,))
    return {"ok": True, "note": public_note(row)}
