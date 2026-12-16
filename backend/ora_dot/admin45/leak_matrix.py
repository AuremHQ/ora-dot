"""Leak matrix — automated regression for cross-user/admin leaks.

Every cell: (actor role, resource, target = self/other/owner) ->
expected allow/deny, executed against the real AdminService. If a
future change opens a leak, a cell flips and the test fails with the
exact cell named. Add a row whenever a new admin surface appears.
"""

from __future__ import annotations

from .service import AdminError, AdminService
from .store import Admin45Store

# (actor, action, target, expect_allow)
MATRIX = [
    # members: no admin surface at all
    ("member", "list_users", "other", False),
    ("member", "logs", "other", False),
    ("member", "usage", "other", False),
    ("member", "usage", "self", False),      # admin API, not self API
    ("member", "chat", "other", False),
    ("member", "chat", "self", False),
    ("member", "suspend", "other", False),
    ("member", "export", "other", False),
    ("member", "delete", "other", False),
    ("member", "quota", "other", False),
    ("member", "role", "other", False),
    ("member", "invite", "other", False),
    # admin: logs+usage+list yes; chat only via explicit audited path
    ("admin", "list_users", "other", True),
    ("admin", "logs", "other", True),
    ("admin", "usage", "other", True),
    ("admin", "chat_no_reason", "other", False),
    ("admin", "chat_no_ack", "other", False),
    ("admin", "chat", "other", True),        # reason+ack+audit
    ("admin", "suspend", "other", True),
    ("admin", "suspend", "owner", False),
    ("admin", "export", "other", True),
    ("admin", "export", "owner", False),
    ("admin", "delete", "owner", False),
    ("admin", "quota", "other", True),
    ("admin", "role", "other", False),       # owner-only
    ("admin", "invite_member", "other", True),
    ("admin", "invite_admin", "other", False),
    # owner: full, but self/last-owner lockout guards still hold
    ("owner", "list_users", "other", True),
    ("owner", "chat", "other", True),
    ("owner", "chat_no_reason", "other", False),
    ("owner", "suspend", "self", False),
    ("owner", "delete", "self", False),
    ("owner", "role_demote_self", "self", False),
    ("owner", "role", "other", True),
    ("owner", "invite_admin", "other", True),
    # suspended admin: nothing (status checked on every call)
    ("suspended_admin", "list_users", "other", False),
    ("suspended_admin", "logs", "other", False),
    ("suspended_admin", "chat", "other", False),
]


def run_matrix(store: Admin45Store | None = None) -> list[dict]:
    """Execute every cell on a fresh store; return per-cell results."""
    store = store or Admin45Store(":memory:")
    svc = AdminService(store)
    owner = store.create_user("owner@example.com", "owner", "owner-pass-123")
    admin = store.create_user("admin@example.com", "admin", "admin-pass-123")
    member = store.create_user("member@example.com", "member",
                               "member-pass-123")
    victim = store.create_user("victim@example.com", "member",
                               "victim-pass-123")
    susp = store.create_user("susp@example.com", "admin", "susp-pass-1234")
    susp.status = "suspended"
    store.update_user(susp)
    store.add_chat(victim.user_id, "user", "victim secret chat")
    actors = {"owner": owner, "admin": admin, "member": member,
              "suspended_admin": susp}

    def target_for(actor, target):
        return {"self": actor, "other": victim, "owner": owner}[target]

    def attempt(actor, action, target):
        t = target_for(actor, target)
        a = actor.user_id
        if action == "list_users":
            rows = svc.list_users(a)
            # leak check inside the allow: list must carry no chat text
            assert "victim secret chat" not in str(rows)
        elif action == "logs":
            svc.list_logs(a)
        elif action == "usage":
            svc.usage(a, t.user_id)
        elif action == "chat":
            svc.read_user_chat(a, t.user_id, reason="abuse report #42",
                               disclosure_ack=True)
        elif action == "chat_no_reason":
            svc.read_user_chat(a, t.user_id, disclosure_ack=True)
        elif action == "chat_no_ack":
            svc.read_user_chat(a, t.user_id, reason="abuse report #42")
        elif action == "suspend":
            svc.suspend(a, t.user_id)
            svc.unsuspend(owner.user_id, t.user_id)  # reset for next cell
        elif action == "export":
            svc.export_user(a, t.user_id)
        elif action == "delete":
            svc.export_user(owner.user_id, t.user_id)
            svc.delete_user(a, t.user_id, confirm=True)
        elif action == "quota":
            svc.set_quota(a, t.user_id, 1000)
        elif action == "role":
            svc.set_role(a, t.user_id, "admin")
            svc.set_role(owner.user_id, t.user_id, "member")
        elif action == "role_demote_self":
            svc.set_role(a, t.user_id, "member")
        elif action == "invite" or action == "invite_member":
            svc.invite(a, f"inv-{actor.role}-{action}@example.com", "member")
        elif action == "invite_admin":
            svc.invite(a, f"invadm-{actor.role}@example.com", "admin")
        else:  # pragma: no cover
            raise AssertionError(action)

    results = []
    for actor_role, action, target, expect in MATRIX:
        actor = actors[actor_role]
        # delete cells destroy the victim; recreate when needed
        if store.get_user(victim.user_id).status == "deleted":
            victim = store.create_user(
                f"victim{len(results)}@example.com", "member",
                "victim-pass-123")
            store.add_chat(victim.user_id, "user", "victim secret chat")
        try:
            attempt(actor, action, target)
            allowed = True
        except AdminError:
            allowed = False
        results.append({
            "actor": actor_role, "action": action, "target": target,
            "expected_allow": expect, "allowed": allowed,
            "pass": allowed == expect})
    return results
