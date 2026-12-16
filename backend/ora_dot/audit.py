"""Audit log — the record of EVERY action ORA dot takes.

Teji's rule (Nov 15): the app acts on its own, like Muse. The audit log is
the one guardrail that stays: every action is written down, so the user can
always see what it did. Append-only — the app never updates or deletes rows.

Secrets are redacted before writing: any key=value pair whose key looks like
a token / password / secret / api key has its value replaced with [REDACTED].
"""

import contextvars
import re
import time
from contextlib import contextmanager
from datetime import UTC, datetime

from . import secret_shapes
from .database import Database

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
    text = secret_shapes.mask(text or "")
    text = _AUTH_HEADER.sub(r"\1[REDACTED]", text)
    text = _BEARER.sub(r"\1[REDACTED]", text)
    return _SECRET_KEY.sub(
        lambda m: re.split(r"[:=]", m.group(0), maxsplit=1)[0] + "=[REDACTED]",
        text,
    )


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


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
    """Append one audit row. Returns the row id."""
    cur = db.execute(
        "INSERT INTO audit_events (ts, actor, kind, action, target, detail, status, duration_ms)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            now_iso(),
            actor,
            kind,
            action,
            redact(target)[:500],
            redact(detail)[:_DETAIL_CAP],
            status,
            int(duration_ms),
        ),
    )
    return cur.lastrowid


def list_events(db: Database, limit: int = 100, offset: int = 0) -> list[dict]:
    rows = db.query(
        "SELECT id, ts, actor, kind, action, target, detail, status, duration_ms"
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
