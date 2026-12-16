"""AdminService — Phase 4 admin rules, transport-independent.

Rules enforced here (not in the UI, not in the router):
- Only owner/admin act; admin cannot touch owner or another admin's
  role; nobody can suspend/delete/demote the LAST owner, and nobody
  can suspend/delete themselves (lockout prevention).
- Suspend/reset/delete revoke live sessions in the same call.
- Delete = export first (hash recorded), explicit confirm, then wipe.
  No export on record -> delete refused.
- Default admin view = users + logs + usage. Chat content needs an
  explicit call with a written reason AND disclosure acknowledgement;
  the audit row is written BEFORE the chat is returned, and the
  disclosure text (shown to users) is a constant here so UI and docs
  cannot drift apart.
- Every mutation is audit-logged with actor + target.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json

from .interfaces import ROLES, UserRecord

CHAT_DISCLOSURE = (
    "Your chats are private by default. An admin cannot see chat "
    "content in the normal admin panel (only account info, logs and "
    "usage numbers). In rare cases (abuse report, legal request, or "
    "support you asked for) an admin may open a specific account's "
    "chats. That access needs a written reason, is recorded in the "
    "audit log before the chats are shown, and the record is kept.")

EXPORT_BEFORE_DELETE_MAX_AGE_HOURS = 24


class AdminError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class AdminService:
    def __init__(self, store, sessions=None, chat=None, usage=None,
                 data_port=None):
        # Reference store implements every port; Phase 0-3 injects its
        # own implementations for the same slots.
        self.store = store
        self.sessions = sessions or store
        self.chat = chat or store
        self.usage_port = usage or store
        self.data = data_port or store

    # -- guards -------------------------------------------------------
    def _actor(self, actor_id: str) -> UserRecord:
        actor = self.store.get_user(actor_id)
        if not actor or actor.status != "active" \
                or actor.role not in ("owner", "admin"):
            raise AdminError("admin access required", 403)
        return actor

    def _target(self, user_id: str) -> UserRecord:
        user = self.store.get_user(user_id)
        if not user or user.status == "deleted":
            raise AdminError("user not found", 404)
        return user

    def _guard_target(self, actor: UserRecord, target: UserRecord,
                      action: str) -> None:
        if actor.user_id == target.user_id and action in (
                "suspend", "delete", "demote"):
            raise AdminError(f"you cannot {action} yourself", 400)
        if target.role == "owner" and actor.role != "owner":
            raise AdminError("only the owner can act on the owner", 403)
        if target.role == "owner" and action in (
                "suspend", "delete", "demote") \
                and self.store.count_owners() <= 1:
            raise AdminError("the last owner cannot be removed", 400)

    # -- users ----------------------------------------------------------
    def list_users(self, actor_id: str) -> list[dict]:
        self._actor(actor_id)
        out = []
        for u in self.store.list_users():
            if u.status == "deleted":
                continue
            row = u.public()
            row["usage"] = self.usage_port.usage_summary(u.user_id)
            row["active_sessions"] = \
                self.sessions.active_session_count(u.user_id)
            out.append(row)   # NOTE: no chat content, by design
        return out

    def invite(self, actor_id: str, email: str, role: str = "member") -> dict:
        actor = self._actor(actor_id)
        if role not in ROLES or role == "owner":
            raise AdminError("invite role must be admin or member")
        if role == "admin" and actor.role != "owner":
            raise AdminError("only the owner can invite an admin", 403)
        delegate = getattr(self.store, "identity_delegate", False)
        if delegate:
            # Wired app: identity is auth_v2 (name, not email) and the
            # invite is auth_v2's 24h one-time token. "email" here is
            # only a label for the panel; claim picks the real name.
            label = (email or "").strip()
            token = self.store.create_invite(label, role, actor_id)
            self.store.audit(actor_id, "invite.create", label,
                             f"role={role} via=auth_v2")
            return {"email": label, "role": role, "invite_token": token,
                    "expires_hours":
                        getattr(self.store, "invite_ttl_hours", 24),
                    "claim_path": "/auth/invite/claim"}
        email = email.strip().lower()
        if "@" not in email or "." not in email.split("@")[-1]:
            raise AdminError("invalid email")
        if self.store.get_by_email(email):
            raise AdminError("account already exists for that email", 409)
        token = self.store.create_invite(email, role, actor_id)
        self.store.audit(actor_id, "invite.create", email, f"role={role}")
        # Token returned ONCE to the inviter to deliver; only its hash
        # is stored. Phase 0-3 mailer can send it instead.
        return {"email": email, "role": role, "invite_token": token,
                "expires_hours": 72}

    def accept_invite(self, token: str, password: str) -> dict:
        if getattr(self.store, "identity_delegate", False):
            raise AdminError(
                "claim via POST /auth/invite/claim (auth_v2)", 400)
        if len(password) < 10:
            raise AdminError("password must be at least 10 characters")
        got = self.store.consume_invite(token)
        if not got:
            raise AdminError("invite invalid or expired", 400)
        email, role = got
        if self.store.get_by_email(email):
            raise AdminError("account already exists for that email", 409)
        user = self.store.create_user(email, role, password)
        self.store.audit(user.user_id, "invite.accept", user.user_id)
        return user.public()

    def suspend(self, actor_id: str, user_id: str, reason: str = "") -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "suspend")
        target.status = "suspended"
        self.store.update_user(target)
        killed = self.sessions.revoke_all_sessions(user_id)  # turant
        self.store.audit(actor_id, "user.suspend", user_id,
                         f"sessions_revoked={killed} reason={reason}")
        return {"user": target.public(), "sessions_revoked": killed}

    def unsuspend(self, actor_id: str, user_id: str) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "unsuspend")
        target.status = "active"
        self.store.update_user(target)
        self.store.audit(actor_id, "user.unsuspend", user_id)
        return {"user": target.public()}

    def set_role(self, actor_id: str, user_id: str, role: str) -> dict:
        actor = self._actor(actor_id)
        if actor.role != "owner":
            raise AdminError("only the owner changes roles", 403)
        if role not in ROLES:
            raise AdminError("unknown role")
        target = self._target(user_id)
        if target.role == "owner" and role != "owner":
            self._guard_target(actor, target, "demote")
        old = target.role
        target.role = role
        self.store.update_user(target)
        self.store.audit(actor_id, "user.role", user_id, f"{old}->{role}")
        return {"user": target.public()}

    def set_quota(self, actor_id: str, user_id: str,
                  quota_bytes: int) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "quota")
        if quota_bytes < 0:
            raise AdminError("quota cannot be negative")
        target.quota_bytes = int(quota_bytes)
        self.store.update_user(target)
        self.store.audit(actor_id, "user.quota", user_id,
                         f"quota_bytes={quota_bytes}")
        return {"user": target.public()}

    def reset_password(self, actor_id: str, user_id: str) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "reset")
        token = self.store.create_reset(user_id)
        killed = self.sessions.revoke_all_sessions(user_id)
        self.store.audit(actor_id, "user.reset_password", user_id,
                         f"sessions_revoked={killed}")
        out = {"reset_token": token, "expires_hours": 24,
               "sessions_revoked": killed}
        minutes = getattr(self.store, "reset_expires_minutes", None)
        if minutes:  # wired app: auth_v2 reset link, 30 min
            out["expires_minutes"] = minutes
            out["expires_hours"] = minutes / 60
            out["confirm_path"] = "/auth/reset/confirm"
        return out

    def complete_reset(self, token: str, new_password: str) -> dict:
        if getattr(self.store, "identity_delegate", False):
            raise AdminError(
                "confirm via POST /auth/reset/confirm (auth_v2)", 400)
        if len(new_password) < 10:
            raise AdminError("password must be at least 10 characters")
        user_id = self.store.consume_reset(token)
        if not user_id:
            raise AdminError("reset token invalid or expired", 400)
        self.store.set_password(user_id, new_password)
        self.sessions.revoke_all_sessions(user_id)
        self.store.audit(user_id, "user.reset_complete", user_id)
        return {"ok": True}

    # -- export then delete ----------------------------------------------
    def export_user(self, actor_id: str, user_id: str) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "export")
        data = self.data.export_user_data(user_id)
        export_id = self.store.record_export(user_id, data, actor_id)
        self.store.audit(actor_id, "user.export", user_id,
                         f"export_id={export_id} bytes={len(data)}")
        return {"export_id": export_id, "user_id": user_id,
                "sha256": hashlib.sha256(data).hexdigest(),
                "data": data.decode()}

    def delete_user(self, actor_id: str, user_id: str,
                    confirm: bool = False) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        self._guard_target(actor, target, "delete")
        if not confirm:
            raise AdminError("delete needs explicit confirm=true")
        export = self.store.latest_export(user_id)
        if not export:
            raise AdminError(
                "export the user first; delete without export refused",
                409)
        killed = self.sessions.revoke_all_sessions(user_id)
        wiped = self.data.wipe_user_data(user_id)
        self.store.audit(actor_id, "user.delete", user_id,
                         f"export_id={export['export_id']} "
                         f"sessions_revoked={killed} wiped={wiped}")
        return {"deleted": user_id, "export_id": export["export_id"],
                "sessions_revoked": killed, "wiped": wiped,
                "backup_note": (
                    "Live data is wiped now. Copies inside encrypted "
                    "backups age out within the 30-day retention; a "
                    "restore re-applies the tombstone so this user "
                    "cannot come back. See docs.")}

    # -- logs + usage (the default admin view) -----------------------------
    def list_logs(self, actor_id: str, **filters) -> list[dict]:
        self._actor(actor_id)
        return self.store.list_audit(**filters)

    def export_logs(self, actor_id: str, fmt: str = "json",
                    **filters) -> bytes:
        self._actor(actor_id)
        rows = self.store.list_audit(limit=1000, **filters)
        self.store.audit(actor_id, "logs.export", "",
                         f"format={fmt} rows={len(rows)}")
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.DictWriter(
                buf, fieldnames=["id", "ts", "actor_id", "action",
                                 "target_id", "detail"])
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in w.fieldnames})
            return buf.getvalue().encode()
        if fmt == "json":
            return json.dumps(rows, indent=2).encode()
        raise AdminError("format must be json or csv")

    def usage(self, actor_id: str, user_id: str) -> dict:
        self._actor(actor_id)
        self._target(user_id)
        return self.usage_port.usage_summary(user_id)

    # -- chat: explicit + audited + disclosed, never default ---------------
    def read_user_chat(self, actor_id: str, user_id: str, *,
                       reason: str = "",
                       disclosure_ack: bool = False,
                       limit: int = 100) -> dict:
        actor = self._actor(actor_id)
        target = self._target(user_id)
        if actor.user_id == target.user_id:
            raise AdminError("use your own chat view for your own chats")
        if len(reason.strip()) < 10:
            raise AdminError(
                "chat access needs a written reason (10+ chars)", 400)
        if not disclosure_ack:
            raise AdminError(
                "chat access needs disclosure_ack=true: " + CHAT_DISCLOSURE,
                400)
        # Audit BEFORE reading: even a failed read leaves the record.
        self.store.audit(actor_id, "chat.admin_read", user_id,
                         f"reason={reason.strip()}")
        messages = self.chat.read_chat(user_id, limit=limit)
        return {"user_id": user_id, "messages": messages,
                "disclosure": CHAT_DISCLOSURE,
                "audited": True}

    # -- owner recovery ------------------------------------------------------
    def create_recovery_codes(self, actor_id: str) -> dict:
        actor = self._actor(actor_id)
        if actor.role != "owner":
            raise AdminError("recovery codes are owner-only", 403)
        codes = self.store.create_recovery_codes(actor_id)
        self.store.audit(actor_id, "owner.recovery_codes_create", actor_id,
                         f"count={len(codes)}")
        return {"codes": codes,
                "note": "Shown once. Store offline. Each code works once."}

    def recovery_drill(self, actor_id: str, code: str) -> dict:
        """Dry-run: prove a code is valid WITHOUT consuming it."""
        actor = self._actor(actor_id)
        if actor.role != "owner":
            raise AdminError("recovery drill is owner-only", 403)
        ok = self.store.use_recovery_code(actor_id, code, consume=False)
        self.store.audit(actor_id, "owner.recovery_drill", actor_id,
                         f"valid={ok}")
        return {"valid": ok, "consumed": False}

    def recover_owner(self, email: str, code: str,
                      new_password: str) -> dict:
        """Locked-out owner path: email + one recovery code -> new
        password, all sessions revoked. Generic error on any failure
        (no oracle for which part was wrong)."""
        if len(new_password) < 10:
            raise AdminError("password must be at least 10 characters")
        user = self.store.get_by_email(email)
        if not user or user.role != "owner" or user.status == "deleted" \
                or not self.store.use_recovery_code(
                    user.user_id, code, consume=True):
            raise AdminError("recovery failed", 400)
        self.store.set_password(user.user_id, new_password)
        if user.status == "suspended":
            user.status = "active"
            self.store.update_user(user)
        killed = self.sessions.revoke_all_sessions(user.user_id)
        self.store.audit(user.user_id, "owner.recovered", user.user_id,
                         f"sessions_revoked={killed}")
        return {"ok": True, "sessions_revoked": killed}
