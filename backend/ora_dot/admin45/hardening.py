"""Phase 5 hardening primitives. Pure stdlib, each unit-tested.

- Brute force: per-account AND per-IP failure counting, lockout with
  exponential backoff, success resets the account counter. The caller
  always answers with the SAME generic message (enumeration-safe).
- CSRF: double-submit token, constant-time compare. Mutating admin
  routes require it; a cross-site form cannot read the cookie to echo
  the header.
- Path traversal: safe_join refuses anything escaping the base dir
  (``..``, absolute paths, symlinked parents).
- Redaction: secrets never reach logs/exports.
"""

from __future__ import annotations

import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

GENERIC_LOGIN_ERROR = "Invalid email or password."
GENERIC_RESET_MESSAGE = (
    "If an account exists for that email, a reset link has been sent.")

_SECRET_RE = re.compile(
    r"(?i)(token|password|passwd|secret|api[_-]?key|auth|credential|"
    r"private[_-]?key)\s*[:=]\s*[^\s,}\"]+")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[^\s,\"]+")


def redact(text: str) -> str:
    text = _BEARER_RE.sub(r"\1[REDACTED]", text or "")
    return _SECRET_RE.sub(
        lambda m: re.split(r"[:=]", m.group(0), maxsplit=1)[0]
        + "=[REDACTED]", text)


# -- brute force -------------------------------------------------------
class LoginGuard:
    """Lock after ``max_failures`` failures inside ``window``; lock
    duration doubles per extra failure (cap ``max_lock``)."""

    def __init__(self, store, max_failures: int = 5,
                 window_minutes: int = 15, base_lock_seconds: int = 60,
                 max_lock_seconds: int = 3600):
        self.store = store
        self.max_failures = max_failures
        self.window = timedelta(minutes=window_minutes)
        self.base_lock = base_lock_seconds
        self.max_lock = max_lock_seconds

    def retry_after_seconds(self, email: str, ip: str,
                            now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        since = (now - self.window).isoformat()
        failures = [t for t in self.store.recent_failures(email, ip, since)
                    if t > self.store.last_success_ts(email)]
        if len(failures) < self.max_failures:
            return 0
        extra = len(failures) - self.max_failures
        lock = min(self.base_lock * (2 ** extra), self.max_lock)
        last = datetime.fromisoformat(failures[-1])
        remaining = lock - (now - last).total_seconds()
        return max(0, int(remaining) + (1 if remaining > 0 else 0))

    def attempt(self, email: str, password: str, ip: str) -> dict:
        """One login attempt. Shape is identical for unknown email,
        wrong password, suspended account and locked account — only
        ``retry_after`` differs, and it is also returned (0) on success
        paths so the field itself is not an oracle."""
        wait = self.retry_after_seconds(email, ip)
        if wait > 0:
            # Still record: hammering during lockout extends it.
            self.store.record_login_attempt(email, ip, False)
            return {"ok": False, "error": GENERIC_LOGIN_ERROR,
                    "retry_after": wait, "user": None}
        user = self.store.check_password(email, password)
        self.store.record_login_attempt(email, ip, user is not None)
        if user is None:
            return {"ok": False, "error": GENERIC_LOGIN_ERROR,
                    "retry_after": self.retry_after_seconds(email, ip),
                    "user": None}
        user.last_login_at = datetime.now(UTC).isoformat()
        self.store.update_user(user)
        return {"ok": True, "error": "", "retry_after": 0,
                "user": user.public()}


# -- CSRF ---------------------------------------------------------------
def issue_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_ok(cookie_token: str | None, header_token: str | None) -> bool:
    if not cookie_token or not header_token:
        return False
    return hmac.compare_digest(cookie_token, header_token)


# -- path traversal -------------------------------------------------------
class PathTraversalError(ValueError):
    pass


def safe_join(base: str | Path, *parts: str) -> Path:
    """Join ``parts`` under ``base`` or raise. Rejects absolute parts,
    ``..`` escapes and symlink escapes (resolved-path check)."""
    base_resolved = Path(base).resolve()
    candidate = base_resolved
    for part in parts:
        if not part or "\x00" in part:
            raise PathTraversalError(f"bad path part: {part!r}")
        p = Path(part)
        if p.is_absolute():
            raise PathTraversalError(f"absolute path refused: {part!r}")
        candidate = candidate / p
    resolved = candidate.resolve()
    if resolved != base_resolved and base_resolved not in resolved.parents:
        raise PathTraversalError(f"path escapes base: {parts!r}")
    return resolved


def safe_member_name(name: str) -> str:
    """For zip/tar members on restore: no absolute, no ``..`` segment,
    no drive letter, no backslash tricks."""
    if not name or "\x00" in name or "\\" in name:
        raise PathTraversalError(f"bad member name: {name!r}")
    if name.startswith("/") or re.match(r"^[a-zA-Z]:", name):
        raise PathTraversalError(f"absolute member refused: {name!r}")
    if any(seg == ".." for seg in name.split("/")):
        raise PathTraversalError(f"traversal member refused: {name!r}")
    return name
