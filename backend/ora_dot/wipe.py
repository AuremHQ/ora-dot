"""Right to delete everything — one-click full wipe (Dot v2, lane F,
item 9.9).

One POST wipes ALL of Dot's data on this PC: every row in every user
table (chats, messages, memory, documents, notes, approvals, tasks,
audit log, vault logins/TOTP/notes, Recall snapshots, preferences,
owner, pairing, devices), the vault key file, and Dot's own managed
document files under <data_dir>/documents/. What it deliberately
does NOT touch:

- Registered documents: they are the user's own files elsewhere on
  the machine — Dot only stored a pointer to them, so wiping the
  pointer is enough and deleting the file would destroy user data.
- The desktop token file: it is the app's credential, not user data.
  The app must still open after a wipe; the user can rotate the
  token separately in Profile.
- The data directory itself and the database file: the schema stays
  (schema_migrations is kept) so the app restarts into a clean,
  working, empty state — a wipe must never brick the install.

The wipe is a live delete under Permission Model v2 rule 4, so the
route requires TWO confirmations (confirm + confirm_again) in one
request, and — when hello_approvals is on — a fresh Windows Hello
``wipe`` token too. The audit event for the wipe is written BEFORE
the tables are emptied (the row itself is wiped, by design); the
returned summary is the durable record, and the UI shows it.
"""

import contextlib
import sqlite3
from pathlib import Path

from .database import Database

# Every user-data table the wipe empties. schema_migrations is NOT
# here on purpose (see the module docstring); the database file
# itself is never deleted.
_WIPE_TABLES = (
    "conversations",
    "messages",
    "audit_events",
    "memory_items",
    "documents",
    "notes",
    "owner",
    "pairing_codes",
    "devices",
    "citations",
    "approvals",
    "scheduled_tasks",
    "browser_agent_runs",
    "preferences",
    "drop_inbox_config",
    "drop_inbox_items",
    "voice_settings",
    "vault_logins",
    "vault_totp",
    "vault_notes",
    "recall_snapshots",
)


def wipe_all(db: Database, data_dir: Path) -> dict:
    """Delete everything listed above. Returns {"ok", "counts",
    "files_deleted"} — counts is rows deleted per table (only
    tables that had rows), files_deleted is how many files were
    removed from disk."""
    data_dir = Path(data_dir)
    counts: dict[str, int] = {}
    for table in _WIPE_TABLES:
        # A table from a newer migration on an old database, or
        # vice versa — the wipe must not stop halfway because
        # one table is missing. Only delete a table that exists.
        row = None
        with contextlib.suppress(sqlite3.Error):
            row = db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
        if row is None:
            continue
        n = int(row["n"])
        if n:
            counts[table] = n
        db.execute(f"DELETE FROM {table}")

    files_deleted = 0
    # The vault key: without it every encrypted vault/Recall entry
    # is unreadable even if a copy of the database survived.
    key_path = data_dir / "vault.key"
    try:
        if key_path.exists():
            key_path.unlink()
            files_deleted += 1
    except OSError:
        pass
    # Dot's own managed documents live here (registered documents
    # point elsewhere and are never deleted — see docstring).
    docs_dir = data_dir / "documents"
    if docs_dir.is_dir():
        for path in sorted(docs_dir.iterdir()):
            try:
                if path.is_file():
                    path.unlink()
                    files_deleted += 1
            except OSError:
                pass
    # Exported files Dot produced.
    exports_dir = data_dir / "exports"
    if exports_dir.is_dir():
        for path in sorted(exports_dir.iterdir()):
            try:
                if path.is_file():
                    path.unlink()
                    files_deleted += 1
            except OSError:
                pass
    return {"ok": True, "counts": counts, "files_deleted": files_deleted}
