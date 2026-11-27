"""Recall snapshots — the opt-in + Hello gate (Dot v2, lane F, item 9.7).

There is deliberately NO capture engine here: Dot does not watch the
screen, record activity, or take snapshots on its own, and this
module cannot start one. What it provides is the policy layer a
future capture feature must go through, so Recall can never exist
silently:

- Snapshots are OFF by default (preference ``recall_opt_in``, "0").
  Nothing is recorded while it is off — ``record_snapshot`` refuses.
- Recording, listing, and reading a snapshot all require a fresh
  Windows Hello verification (a one-time ``recall`` token) on top of
  the opt-in. No token, no snapshot — even with the opt-in on.
- Snapshot content is encrypted at rest with the vault key
  (``vault.get_key`` / Fernet), like a vault entry: a stolen
  database file does not leak Recall data. Listings carry the kind
  and a short summary only — never content.
- Turning the opt-in OFF deletes every stored snapshot at once:
  snapshots exist only under the opt-in.
- Deleting one snapshot is a live delete, so it needs the v2
  double-confirm (confirm + confirm_again), enforced by the route.

The ``hello_verified`` argument on the recording/reading functions
is the caller passing in "a recall token was consumed for this
request". The module never mints tokens itself — the API route does
that after the OS prompt passes.
"""

from pathlib import Path

from . import vault
from .audit import now_iso
from .database import Database, row_to_dict
from .hello import PREF_RECALL_OPT_IN, hello_required

_SUMMARY_MAX = 500
_CONTENT_MAX = 100_000


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def is_opted_in(db: Database) -> bool:
    return hello_required(db, PREF_RECALL_OPT_IN)


def _public(row: dict) -> dict:
    """A snapshot as the API ever shows it in a list: no content,
    no ciphertext — kind + summary + time only."""
    return {
        "id": row["id"],
        "kind": row["kind"],
        "summary": row["summary"],
        "created_at": row["created_at"],
    }


def record_snapshot(db: Database, data_dir: Path, kind: str,
                    summary: str, content: str,
                    hello_verified: bool) -> dict:
    """Store one snapshot. Refuses unless Recall is opted in AND a
    fresh Hello check passed for this request. Returns {"ok",
    "snapshot"} (public shape) or an error dict."""
    if not is_opted_in(db):
        return _err("Recall snapshots are off — turn them on in "
                    "Settings first (opt-in). Nothing was recorded.")
    if not hello_verified:
        return _err("A Windows Hello check is needed before a Recall "
                    "snapshot can be recorded. Nothing was recorded.")
    kind = (kind or "").strip()[:100]
    summary = (summary or "").strip()
    if not kind:
        return _err("kind must not be empty")
    if not summary:
        return _err("summary must not be empty")
    if len(summary) > _SUMMARY_MAX:
        return _err(f"summary must be at most {_SUMMARY_MAX} characters")
    if not isinstance(content, str) or not content:
        return _err("content must not be empty")
    if len(content) > _CONTENT_MAX:
        return _err(f"content must be at most {_CONTENT_MAX} characters")
    now = now_iso()
    enc = vault._encrypt(data_dir, content)
    cur = db.execute(
        "INSERT INTO recall_snapshots (kind, summary, content_enc, "
        "created_at) VALUES (?, ?, ?, ?)",
        (kind, summary, enc, now),
    )
    row = db.query_one(
        "SELECT * FROM recall_snapshots WHERE id = ?", (cur.lastrowid,))
    return {"ok": True, "snapshot": _public(row_to_dict(row))}


def list_snapshots(db: Database, hello_verified: bool) -> dict:
    """All snapshots, newest first — public shape only. Refuses
    unless opted in AND a fresh Hello check passed."""
    if not is_opted_in(db):
        return _err("Recall snapshots are off — nothing is stored.")
    if not hello_verified:
        return _err("A Windows Hello check is needed to see Recall "
                    "snapshots.")
    rows = db.query("SELECT * FROM recall_snapshots ORDER BY id DESC")
    return {"ok": True,
            "snapshots": [_public(row_to_dict(r)) for r in rows]}


def get_snapshot(db: Database, data_dir: Path, snapshot_id: int,
                 hello_verified: bool) -> dict:
    """One snapshot with its content decrypted — the only function
    that ever returns snapshot content, and only after opt-in +
    a fresh Hello check."""
    if not is_opted_in(db):
        return _err("Recall snapshots are off — nothing is stored.")
    if not hello_verified:
        return _err("A Windows Hello check is needed to open a Recall "
                    "snapshot.")
    row = db.query_one(
        "SELECT * FROM recall_snapshots WHERE id = ?", (snapshot_id,))
    if row is None:
        return _err(f"snapshot {snapshot_id} not found")
    row = row_to_dict(row)
    try:
        content = vault._decrypt(data_dir, row["content_enc"])
    except ValueError as e:
        return _err(str(e))
    out = _public(row)
    out["content"] = content
    return {"ok": True, "snapshot": out}


def delete_snapshot(db: Database, snapshot_id: int) -> dict:
    """Hard-delete one snapshot. The double-confirm is enforced by
    the API route, not here — direct callers are the route and the
    tests."""
    row = db.query_one(
        "SELECT * FROM recall_snapshots WHERE id = ?", (snapshot_id,))
    if row is None:
        return _err(f"snapshot {snapshot_id} not found")
    db.execute("DELETE FROM recall_snapshots WHERE id = ?", (snapshot_id,))
    return {"ok": True, "snapshot": _public(row_to_dict(row))}


def delete_all_snapshots(db: Database) -> int:
    """Delete every snapshot — used when the owner turns Recall off.
    Returns how many were deleted."""
    rows = db.query("SELECT id FROM recall_snapshots")
    db.execute("DELETE FROM recall_snapshots")
    return len(rows)
