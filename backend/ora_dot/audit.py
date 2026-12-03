"""Audit log — the record of EVERY action ORA dot takes.

Teji's rule (Nov 15): the app acts on its own, like Muse. The audit log is
the one guardrail that stays: every action is written down, so the user can
always see what it did. Append-only — the app never updates or deletes rows.

Secrets are redacted before writing: any key=value pair whose key looks like
a token / password / secret / api key has its value replaced with [REDACTED].
"""

import contextvars
import hashlib
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

from .database import Database, row_to_dict

_SECRET_KEY = re.compile(
    r"(?i)(token|password|passwd|secret|api[_-]?key|auth|credential|private[_-]?key)\s*[:=]\s*[^,\s}\"]+"
)
_BEARER = re.compile(r"(?i)(bearer\s+)[^\s,\"]+")
_AUTH_HEADER = re.compile(r"(?i)(authorization\s*:\s*)[^\n'\"]+")
_DETAIL_CAP = 4000

# G6 (temporary chats leave no audit trace): a per-context flag that
# suppresses audit rows. tools.run_tool sets it when audit_events=False
# so the nested browser calls (browser._audit writes its own rows) are
# suppressed too — without threading a flag through ~40 handler
# signatures. A ContextVar (not a global bool) so concurrent runs in
# other contexts are unaffected, and asyncio.to_thread copies the
# context per submission, so a suppression set inside a worker thread
# can never leak back into the event loop.
_AUDIT_SUPPRESSED = contextvars.ContextVar("_AUDIT_SUPPRESSED",
                                           default=False)


@contextmanager
def suppress_audit():
    """Suppress audit rows inside the block (temporary chats)."""
    token = _AUDIT_SUPPRESSED.set(True)
    try:
        yield
    finally:
        _AUDIT_SUPPRESSED.reset(token)


def audit_suppressed() -> bool:
    """True while the current context is suppressing audit rows."""
    return _AUDIT_SUPPRESSED.get()


def redact(text: str) -> str:
    text = _AUTH_HEADER.sub(r"\1[REDACTED]", text or "")
    text = _BEARER.sub(r"\1[REDACTED]", text)
    return _SECRET_KEY.sub(
        lambda m: re.split(r"[:=]", m.group(0), maxsplit=1)[0] + "=[REDACTED]",
        text,
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_event(
    db: Database,
    *,
    actor: str,
    kind: str,
    action: str,
    target: str = "",
    detail: str = "",
    status: str = "ok",
    duration_ms: int = 0,
) -> int:
    """Append one audit row. Returns the row id.

    X1: every row is hash-chained (see _insert_event) — the entry
    hash covers all stored fields plus the previous entry's hash, so
    an edit, a forged hash or a deleted row is detected by
    verify_event_log. Arguments are not stored here (use
    append_event, which stores only their hash).
    """
    return _insert_event(
        db,
        ts=now_iso(),
        actor=actor,
        kind=kind,
        action=action,
        target=redact(target)[:500],
        detail=redact(detail)[:_DETAIL_CAP],
        status=status,
        duration_ms=int(duration_ms),
        arguments_hash=hash_arguments(None),
        approval_id=None,
        provenance=[],
        result=status,
    )["id"]


def list_events(db: Database, limit: int = 100, offset: int = 0) -> list[dict]:
    rows = db.query(
        "SELECT id, ts, actor, kind, action, target, detail, status,"
        " duration_ms, arguments_hash, prev_hash, entry_hash,"
        " approval_id, provenance, result"
        " FROM audit_events ORDER BY id DESC LIMIT ? OFFSET ?",
        (max(1, min(limit, 500)), max(0, offset)),
    )
    return [dict(r) for r in rows]


def count_events(db: Database) -> int:
    row = db.query_one("SELECT COUNT(*) AS n FROM audit_events")
    return int(row["n"]) if row else 0


class Timer:
    """Tiny wall-clock timer for audit duration_ms."""

    def __init__(self):
        self._t0 = time.monotonic()

    def ms(self) -> int:
        return int((time.monotonic() - self._t0) * 1000)


# --- X1: hash-chained append-only event log ---------------------------
# Contract §2: arguments are stored as a HASH ONLY (never the raw
# values — a secret in the arguments must never land in the log);
# each entry links to the previous entry's hash, so editing, forging
# or deleting a row breaks the chain and verify_event_log reports it.
# There is deliberately NO update_event / delete_event API.

_GENESIS_PREV_HASH = "0" * 64

_EVENT_HASH_FIELDS = (
    "ts", "actor", "kind", "action", "target", "detail", "status",
    "duration_ms", "arguments_hash", "approval_id", "provenance",
    "result", "prev_hash",
)


def _canonical_json(value) -> str:
    """Canonical JSON: sorted keys, no whitespace, unicode kept —
    the same value always hashes the same way, whatever the key
    order or the caller's dict layout."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def hash_arguments(args) -> str:
    """64-hex sha256 of the canonical JSON of ``args``.

    Order-insensitive for dict keys; None hashes deterministically
    too. Only the hash is ever stored — the raw arguments (which may
    hold secrets or a megabyte of text) never reach the database.
    """
    return hashlib.sha256(
        _canonical_json(args).encode("utf-8")).hexdigest()


def _last_entry_hash(db: Database) -> str:
    row = db.query_one(
        "SELECT entry_hash FROM audit_events ORDER BY id DESC LIMIT 1")
    if row is None:
        return _GENESIS_PREV_HASH
    stored = row["entry_hash"]
    return stored if stored else _GENESIS_PREV_HASH


def _insert_event(db: Database, *, ts: str, actor: str, kind: str,
                  action: str, target: str, detail: str, status: str,
                  duration_ms: int, arguments_hash: str,
                  approval_id, provenance: list, result: str) -> dict:
    """Insert one chained row; returns {"id", "prev_hash",
    "entry_hash"}.

    ``provenance`` is a list of §3 labels; it is stored as JSON and
    hashed as the list, so verify rebuilds the identical fields.
    """
    prev_hash = _last_entry_hash(db)
    fields = {
        "ts": ts, "actor": actor, "kind": kind, "action": action,
        "target": target, "detail": detail, "status": status,
        "duration_ms": int(duration_ms),
        "arguments_hash": arguments_hash, "approval_id": approval_id,
        "provenance": list(provenance), "result": result,
        "prev_hash": prev_hash,
    }
    entry_hash = hashlib.sha256(
        _canonical_json(fields).encode("utf-8")).hexdigest()
    cur = db.execute(
        "INSERT INTO audit_events (ts, actor, kind, action, target,"
        " detail, status, duration_ms, arguments_hash, prev_hash,"
        " entry_hash, approval_id, provenance, result)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts, actor, kind, action, target, detail, status,
         int(duration_ms), arguments_hash, prev_hash, entry_hash,
         approval_id, json.dumps(list(provenance)), result),
    )
    return {"id": cur.lastrowid, "prev_hash": prev_hash,
            "entry_hash": entry_hash}


def _normalise_provenance(provenance) -> list:
    if provenance is None:
        return []
    if isinstance(provenance, str):
        return [provenance]
    return [str(p) for p in provenance]


def append_event(db: Database, *, actor: str, action: str,
                 arguments=None, approval_id=None, provenance=(),
                 result=None, kind: str = "tool") -> dict:
    """Append one X1 event-log entry. Arguments are stored as a hash
    only — the returned dict and the database row never contain the
    raw argument values (no secrets, no megabyte blobs)."""
    args_hash = hash_arguments(arguments)
    prov = _normalise_provenance(provenance)
    result_text = "" if result is None else str(result)
    if result_text in ("ok", ""):
        status = "ok"
    elif result_text == "refused":
        status = "refused"
    elif result_text == "pending":
        status = "pending"
    else:
        status = "failed"
    ts = now_iso()
    inserted = _insert_event(
        db, ts=ts, actor=actor, kind=kind, action=action, target="",
        detail=f"result={result_text}", status=status, duration_ms=0,
        arguments_hash=args_hash, approval_id=approval_id,
        provenance=prov, result=result_text,
    )
    return {
        "id": inserted["id"], "actor": actor, "action": action,
        "arguments_hash": args_hash, "approval_id": approval_id,
        "provenance": prov, "result": result, "ts": ts,
        "prev_hash": inserted["prev_hash"],
        "entry_hash": inserted["entry_hash"],
        "kind": kind, "status": status,
    }


def _row_to_event(row) -> dict:
    event = row_to_dict(row)
    try:
        event["provenance"] = json.loads(event.get("provenance") or "[]")
    except (ValueError, TypeError):
        event["provenance"] = []
    if not isinstance(event["provenance"], list):
        event["provenance"] = [event["provenance"]]
    return event


def get_event(db: Database, event_id: int) -> dict | None:
    """One entry by id, or None. Provenance comes back as a list."""
    try:
        row = db.query_one("SELECT * FROM audit_events WHERE id = ?",
                           (event_id,))
    except Exception:  # noqa: BLE001 — a bad id is "not found"
        return None
    return _row_to_event(row) if row is not None else None


def verify_event_log(db: Database) -> dict:
    """Verify the whole chain. Returns {"ok", "tampered", "checked"}.

    An entry is tampered when its stored entry_hash does not match
    the hash recomputed from its stored fields, or when its
    prev_hash does not match the previous entry's stored hash —
    so an in-place edit, a forged hash, or a deleted middle entry
    all break verification (a deletion breaks the NEXT entry's
    link; deleting the first entry breaks the genesis link).
    """
    rows = db.query("SELECT * FROM audit_events ORDER BY id ASC")
    tampered: list[int] = []
    prev_hash = _GENESIS_PREV_HASH
    for row in rows:
        event = _row_to_event(row)
        stored = event.get("entry_hash") or ""
        fields = {}
        for key in _EVENT_HASH_FIELDS:
            value = event.get(key)
            if key == "provenance":
                value = list(value or [])
            fields[key] = value
        recomputed = hashlib.sha256(
            _canonical_json(fields).encode("utf-8")).hexdigest()
        if stored != recomputed or event.get("prev_hash") != prev_hash:
            tampered.append(event["id"])
        prev_hash = stored if stored else prev_hash
    return {"ok": not tampered, "tampered": tampered,
            "checked": len(rows)}


# Alias: the chain verifier under its other name.
verify_chain = verify_event_log
