"""App settings (Dot presentation guide spec 12 — Settings gear).

The Settings pages read and write here. Everything is stored on this
PC only, in the existing ``preferences`` table (database.py) — no new
table, no new migration. Keys are allow-listed: an unknown key is
refused, never stored.

The three settings (all booleans, all default on):
- ``notifications_enabled`` — Dot may notify when a long task
  finishes or an approval waits. Dot sends no desktop notifications
  yet (the toast / OS-notify build owns that); this preference is
  saved now and that build will honour it.
- ``quiet_hours`` — no notifications 22:00–08:00 local, except a
  blocker. Same honest limit: stored now, honoured when the
  notifier lands.
- ``notify_long_tasks`` — notify when a long task finishes (as
  opposed to only when an approval waits).

Also here: ``erase_all_user_data`` — the dangerous setting at the
bottom of Settings → Privacy (guide feature 11: delete-all = type
the name). It wipes the user's content — chats, documents (managed
files deleted from disk too, like a single document delete),
notes, memories, approvals, scheduled tasks, saved logins, Drop
Inbox items, citations, browser-agent runs — and keeps the owner
row, the settings themselves, paired devices, and the audit log
(the erase itself is audited, so the log is the receipt). It never
touches the desktop token.
"""

import contextlib
from pathlib import Path

from . import pairing
from .database import Database
from .profile import get_preference, set_preference

# key -> default. The values are what is stored; the Settings pages
# show the current value at a glance.
SETTING_DEFAULTS: dict[str, bool] = {
    "notifications_enabled": True,
    "quiet_hours": True,
    "notify_long_tasks": True,
}

_PREFIX = "settings."

# User-content tables wiped by erase-all. The owner row, preferences,
# devices, pairing codes, voice settings, drop-inbox config and the
# audit log are deliberately NOT here (see the module docstring).
_ERASE_TABLES = (
    "messages",
    "conversations",
    "documents",
    "notes",
    "memory_items",
    "approvals",
    "scheduled_tasks",
    "vault_logins",
    "drop_inbox_items",
    "citations",
    "browser_agent_runs",
)


def _key(name: str) -> str:
    return f"{_PREFIX}{name}"


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    if raw == "true":
        return True
    if raw == "false":
        return False
    return default


def get_app_settings(db: Database) -> dict[str, bool]:
    """The current settings — stored values, or the defaults when a
    key was never saved."""
    return {
        name: _parse_bool(get_preference(db, _key(name), None), default)
        for name, default in SETTING_DEFAULTS.items()
    }


def update_app_settings(db: Database, patch: dict) -> dict:
    """Apply an allow-listed patch. Unknown keys and non-boolean
    values are refused with the patch untouched — a bad value never
    half-applies."""
    unknown = sorted(k for k in patch if k not in SETTING_DEFAULTS)
    if unknown:
        return {"ok": False, "error": f"unknown setting(s): {', '.join(unknown)}"}
    bad = sorted(k for k, v in patch.items() if not isinstance(v, bool))
    if bad:
        return {
            "ok": False,
            "error": f"setting(s) must be true/false: {', '.join(bad)}",
        }
    for name, value in patch.items():
        set_preference(db, _key(name), "true" if value else "false")
    return {"ok": True, "settings": get_app_settings(db)}


def erase_all_user_data(db: Database, data_dir: Path) -> dict[str, int]:
    """Wipe the user's content (see the module docstring). Managed
    document files are deleted from disk first, exactly like a
    single document delete; registered files are left alone.
    Returns the per-table row counts."""
    deleted: dict[str, int] = {}
    # Managed files first — once the rows are gone the paths are too.
    managed = db.query(
        "SELECT path FROM documents WHERE managed = 1"
    )
    for row in managed:
        # A stuck file must not fail the erase.
        with contextlib.suppress(OSError, IndexError, TypeError):
            Path(row["path"]).unlink(missing_ok=True)
    for table in _ERASE_TABLES:
        row = db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
        deleted[table] = row["n"] if row is not None else 0
        db.execute(f"DELETE FROM {table}")
    return deleted


def erase_confirmation_name(db: Database) -> str | None:
    """The name the user must type to erase everything (feature 11:
    delete-all = type the name) — the owner's display name, or None
    before setup."""
    owner = pairing.get_owner(db)
    return owner["name"] if owner is not None else None
