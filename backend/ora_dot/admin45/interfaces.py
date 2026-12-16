"""Interfaces Phase 4+5 needs from Phase 0-3 (parallel lanes).

Phase 0-3 own: real user accounts, login/sessions, per-user data
isolation, chat storage, usage metering. None of that exists on main
ff32da6c yet, so this lane does NOT invent a second user system inside
the product. It defines the exact ports it needs; ``store.py`` ships a
reference SQLite implementation used by the tests and usable as the
starting point, and the integration note in
docs/phase45-admin-backup-hardening.md says what Phase 0-3 must wire.

Roles: ``owner`` (the one founder account) > ``admin`` > ``member``.
Status: ``active`` | ``suspended`` | ``deleted``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

ROLES = ("owner", "admin", "member")
STATUSES = ("active", "suspended", "deleted")


@dataclass
class UserRecord:
    user_id: str
    email: str
    role: str = "member"
    status: str = "active"
    quota_bytes: int = 0          # 0 = no quota set yet
    used_bytes: int = 0
    created_at: str = ""
    last_login_at: str = ""

    def public(self) -> dict:
        """What the admin list may show. Never password hashes/tokens."""
        return {
            "user_id": self.user_id, "email": self.email,
            "role": self.role, "status": self.status,
            "quota_bytes": self.quota_bytes,
            "used_bytes": self.used_bytes,
            "created_at": self.created_at,
            "last_login_at": self.last_login_at,
        }


class UserStore(Protocol):
    def get_user(self, user_id: str) -> UserRecord | None: ...
    def get_by_email(self, email: str) -> UserRecord | None: ...
    def list_users(self) -> list[UserRecord]: ...
    def create_user(self, email: str, role: str) -> UserRecord: ...
    def update_user(self, user: UserRecord) -> None: ...
    def count_owners(self) -> int: ...


class SessionRevoker(Protocol):
    """Phase 0-3 session store. Suspend/reset/delete must kill live
    sessions IMMEDIATELY (same request), not at next login."""

    def revoke_all_sessions(self, user_id: str) -> int: ...
    def active_session_count(self, user_id: str) -> int: ...


class ChatReader(Protocol):
    """Chat content. Admin default = NO access (logs+usage only).
    Only reached through AdminService.read_user_chat, which demands an
    explicit reason + disclosure acknowledgement and audits first."""

    def read_chat(self, user_id: str, limit: int = 100) -> list[dict]: ...


class UsageReader(Protocol):
    def usage_summary(self, user_id: str) -> dict: ...


class UserDataPort(Protocol):
    """Export-then-wipe for delete. Export must succeed and be hashed
    before wipe is allowed; wipe removes the user's own data only."""

    def export_user_data(self, user_id: str) -> bytes: ...
    def wipe_user_data(self, user_id: str) -> dict: ...


@dataclass
class AuditEntry:
    ts: str
    actor_id: str
    action: str
    target_id: str = ""
    detail: str = ""
    extra: dict = field(default_factory=dict)
