"""Social account registry (T9-wire, dot-gaps gap 10).

The REAL registry replacing the T9-prompt stub read: the same file
shape (<data_dir>/social-accounts.json,
{"accounts": [{"platform": "instagram", "account_id": "@auremloop"}]})
— platform + account_id ONLY, never a secret. Credentials live
only in the vault (vault.py), keyed by platform + account_id; this
module is the one place that writes both sides together.

- list_accounts: missing / corrupt / wrong-shaped file reads as no
  accounts, never breaks a turn, never invents one. Malformed
  entries are skipped. Values are flattened to one line each at
  read time, and rendered into the prompt only inside quotes
  (agent._quoted_description) — a registry value carrying a newline
  must not break out of its own line.
- add_account: the ONLY write path (API route; never a chat tool —
  a credential must never travel through model-visible chat text).
  The credential value is allowed to appear only in the request
  body and as the argument to the vault write call. Re-adding an
  existing account rotates the stored credential.
- remove_account: deletes the vault login(s) AND the registry row.
"""

import json
import os
from pathlib import Path

from . import vault as _vault

SOCIAL_ACCOUNTS_REGISTRY_FILE = "social-accounts.json"

# Platforms with a wired connector. A platform joins this set when
# its client module lands (instagram first); the registry never
# lists an account Dot has no connector for.
SUPPORTED_SOCIAL_PLATFORMS = {"instagram"}

_ACCOUNT_ID_MAX = 100
_CREDENTIAL_MAX = 512  # vault.create_login's password limit


def _normalise_platform(platform) -> str:
    return str(platform or "").strip().lower()


def _normalise_account_id(account_id) -> str:
    return str(account_id or "").strip()


def _entry(platform: str, account_id: str) -> dict:
    return {"platform": platform, "account_id": account_id}


def _is_well_formed(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    platform = _normalise_platform(entry.get("platform"))
    account_id = _normalise_account_id(entry.get("account_id"))
    return bool(platform and account_id)


def list_accounts(data_dir) -> list[dict]:
    """The social accounts on Dot's list, as platform + id dicts.
    Empty when the registry file is missing, corrupt, or holds no
    well-formed entries. Fail-soft by design — no registry state
    must ever break a turn."""
    path = Path(data_dir) / SOCIAL_ACCOUNTS_REGISTRY_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no registry, no failure
        return []
    if not isinstance(data, dict):
        return []
    accounts = data.get("accounts") or []
    if not isinstance(accounts, list):
        return []
    out = []
    seen = set()
    for entry in accounts:
        if not _is_well_formed(entry):
            continue
        platform = _normalise_platform(entry.get("platform"))
        # Values are rendered into the system prompt, so they are
        # flattened to one line each — a registry value carrying a
        # newline must not break out of its own line. Quoting happens
        # at render (agent.social_accounts_text / social_handoff_text
        # use _quoted_description, same as the T1 skill descriptions),
        # so a smuggled clause reaches the prompt only inside quotes.
        account_id = " ".join(
            _normalise_account_id(entry.get("account_id")).split())
        key = (platform, account_id.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(_entry(platform, account_id))
    return out


def _write_registry(data_dir, accounts: list[dict]) -> None:
    """Atomic registry write (temp file + replace), 0600: a
    half-written registry must never be read back."""
    path = Path(data_dir) / SOCIAL_ACCOUNTS_REGISTRY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(
            {"accounts": accounts}, indent=2).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def find_account(data_dir, platform: str, account_id: str) -> dict | None:
    """One registry entry by platform + id (case-insensitive id
    match, '@' optional), or None."""
    platform = _normalise_platform(platform)
    wanted = _normalise_account_id(account_id).lstrip("@").lower()
    for entry in list_accounts(data_dir):
        if entry["platform"] != platform:
            continue
        if entry["account_id"].lstrip("@").lower() == wanted:
            return entry
    return None


def add_account(db, data_dir, platform, account_id,
                credential) -> dict:
    """Add an account: registry row + credential in the vault.

    The credential value is passed straight to the vault write and
    appears nowhere else — not in the registry file, not in the
    returned dict, not in any log or audit detail (the caller logs
    platform + id only). Re-adding an existing account rotates the
    stored credential (new login created FIRST, old logins deleted
    after — a failed create leaves the old credential working);
    the registry keeps exactly one row. Fail closed: a bad platform,
    a bad id, or a vault refusal stores nothing anywhere."""
    platform = _normalise_platform(platform)
    account_id = _normalise_account_id(account_id)
    if platform not in SUPPORTED_SOCIAL_PLATFORMS:
        return {"ok": False,
                "error": f"social posting for '{platform}' is not wired "
                         f"yet — only "
                         f"{', '.join(sorted(SUPPORTED_SOCIAL_PLATFORMS))} "
                         f"is connected"}
    if not account_id:
        return {"ok": False, "error": "account_id must not be empty"}
    if len(account_id) > _ACCOUNT_ID_MAX:
        return {"ok": False,
                "error": f"account_id must be at most "
                         f"{_ACCOUNT_ID_MAX} characters"}
    if any(ch.isspace() for ch in account_id):
        return {"ok": False,
                "error": "account_id must not contain spaces or newlines"}
    if not isinstance(credential, str) or not credential:
        return {"ok": False, "error": "credential must not be empty"}
    if len(credential) > _CREDENTIAL_MAX:
        return {"ok": False,
                "error": f"credential must be at most "
                         f"{_CREDENTIAL_MAX} characters"}
    accounts = list_accounts(data_dir)
    existing = find_account(data_dir, platform, account_id)
    added_row = existing is None
    if added_row:
        accounts.append(_entry(platform, account_id))
    # Vault first: a vault refusal must not leave a registry row
    # pointing at an account with no credential. Create BEFORE
    # deleting: on a re-add the old login is deleted only after
    # the new one exists, so a failed create leaves the old
    # credential working instead of destroying it.
    site = _vault.social_site(platform)
    created = _vault.create_login(db, Path(data_dir), site, account_id,
                                  credential)
    if not created.get("ok"):
        return {"ok": False,
                "error": str(created.get("error", "could not store "
                         "the credential in the vault"))}
    new_id = (created.get("login") or {}).get("id")
    if new_id is not None:
        _vault.delete_social_token(db, platform, account_id,
                                   except_id=new_id)
    if added_row:
        try:
            _write_registry(data_dir, accounts)
        except OSError as e:
            # The credential is stored but the registry row is not:
            # roll the vault write back rather than leave an account
            # Dot cannot see (and therefore cannot post to).
            _vault.delete_social_token(db, platform, account_id)
            return {"ok": False,
                    "error": f"could not write the account registry: {e}"}
    return {"ok": True, "account": _entry(platform, account_id)}


def remove_account(db, data_dir, platform, account_id) -> dict:
    """Remove an account: deletes the vault login(s) AND the
    registry row. Fail closed when the account is not on Dot's
    list — nothing is deleted then."""
    platform = _normalise_platform(platform)
    account_id = _normalise_account_id(account_id)
    entry = find_account(data_dir, platform, account_id)
    if entry is None:
        return {"ok": False,
                "error": f"{platform} {account_id} is not on Dot's list "
                         f"— add the account first"}
    removed_vault = _vault.delete_social_token(db, platform, account_id)
    kept = [a for a in list_accounts(data_dir)
            if not (a["platform"] == entry["platform"]
                    and a["account_id"].lower()
                    == entry["account_id"].lower())]
    _write_registry(data_dir, kept)
    return {"ok": True, "account": entry,
            "removed_vault_logins": removed_vault}
