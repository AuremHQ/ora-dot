"""Phase 4 admin rules against the reference store (real SQLite)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.admin45.service import AdminError, AdminService  # noqa: E402
from ora_dot.admin45.store import Admin45Store  # noqa: E402


@pytest.fixture()
def env():
    store = Admin45Store(":memory:")
    svc = AdminService(store)
    owner = store.create_user("owner@x.com", "owner", "owner-pass-123")
    admin = store.create_user("admin@x.com", "admin", "admin-pass-123")
    member = store.create_user("member@x.com", "member", "member-pass-1")
    store.add_chat(member.user_id, "user", "private chat text")
    store.record_usage(member.user_id, requests=3, tokens=42)
    return store, svc, owner, admin, member


def test_list_users_logs_usage_only_no_chat(env):
    _store, svc, _owner, admin, member = env
    rows = svc.list_users(admin.user_id)
    assert {r["email"] for r in rows} == {
        "owner@x.com", "admin@x.com", "member@x.com"}
    assert "private chat text" not in str(rows)
    m = [r for r in rows if r["email"] == "member@x.com"][0]
    assert m["usage"]["requests"] == 3 and m["usage"]["tokens"] == 42
    with pytest.raises(AdminError):
        svc.list_users(member.user_id)


def test_invite_accept_single_use_and_role_gate(env):
    _store, svc, owner, admin, _member = env
    inv = svc.invite(admin.user_id, "new@x.com", "member")
    user = svc.accept_invite(inv["invite_token"], "new-pass-12345")
    assert user["email"] == "new@x.com" and user["role"] == "member"
    with pytest.raises(AdminError):  # replay
        svc.accept_invite(inv["invite_token"], "new-pass-12345")
    with pytest.raises(AdminError):  # admin cannot invite admin
        svc.invite(admin.user_id, "a2@x.com", "admin")
    with pytest.raises(AdminError):  # nobody invites an owner
        svc.invite(owner.user_id, "o2@x.com", "owner")
    with pytest.raises(AdminError):  # duplicate email
        svc.invite(owner.user_id, "member@x.com", "member")


def test_suspend_kills_live_session_turant(env):
    store, svc, _owner, admin, member = env
    token = store.create_session(member.user_id)
    assert store.session_valid(token) == member.user_id
    out = svc.suspend(admin.user_id, member.user_id, "abuse")
    assert out["sessions_revoked"] == 1
    assert store.session_valid(token) is None          # turant dead
    assert store.check_password("member@x.com", "member-pass-1") is None
    svc.unsuspend(admin.user_id, member.user_id)
    assert store.session_valid(token) is None          # old stays dead
    assert store.check_password("member@x.com", "member-pass-1")


def test_delete_needs_export_then_wipes(env):
    store, svc, owner, admin, member = env
    token = store.create_session(member.user_id)
    with pytest.raises(AdminError):                    # no export yet
        svc.delete_user(admin.user_id, member.user_id, confirm=True)
    with pytest.raises(AdminError):                    # no confirm
        svc.delete_user(admin.user_id, member.user_id)
    exp = svc.export_user(admin.user_id, member.user_id)
    assert "private chat text" in exp["data"] and len(exp["sha256"]) == 64
    out = svc.delete_user(admin.user_id, member.user_id, confirm=True)
    assert out["sessions_revoked"] == 1
    assert store.session_valid(token) is None
    assert store.read_chat(member.user_id) == []
    assert store.get_user(member.user_id).status == "deleted"
    assert store.tombstones()[0]["user_id"] == member.user_id
    assert "member@x.com" not in [r["email"]
                                  for r in svc.list_users(owner.user_id)]


def test_reset_revokes_and_token_single_use(env):
    store, svc, _owner, admin, member = env
    token = store.create_session(member.user_id)
    out = svc.reset_password(admin.user_id, member.user_id)
    assert store.session_valid(token) is None
    svc.complete_reset(out["reset_token"], "brand-new-pass-1")
    assert store.check_password("member@x.com", "brand-new-pass-1")
    with pytest.raises(AdminError):
        svc.complete_reset(out["reset_token"], "brand-new-pass-2")


def test_role_quota_and_last_owner_guards(env):
    store, svc, owner, admin, member = env
    with pytest.raises(AdminError):                    # admin: no roles
        svc.set_role(admin.user_id, member.user_id, "admin")
    svc.set_role(owner.user_id, member.user_id, "admin")
    assert store.get_user(member.user_id).role == "admin"
    with pytest.raises(AdminError):                    # last owner demote
        svc.set_role(owner.user_id, owner.user_id, "member")
    with pytest.raises(AdminError):                    # self suspend
        svc.suspend(owner.user_id, owner.user_id)
    with pytest.raises(AdminError):                    # admin vs owner
        svc.suspend(admin.user_id, owner.user_id)
    svc.set_quota(admin.user_id, member.user_id, 5000)
    assert store.get_user(member.user_id).quota_bytes == 5000
    with pytest.raises(AdminError):
        svc.set_quota(admin.user_id, member.user_id, -1)


def test_chat_explicit_audited_disclosed(env):
    _store, svc, owner, admin, member = env
    with pytest.raises(AdminError):                    # no reason
        svc.read_user_chat(admin.user_id, member.user_id,
                           disclosure_ack=True)
    with pytest.raises(AdminError):                    # no ack
        svc.read_user_chat(admin.user_id, member.user_id,
                           reason="abuse report 42")
    out = svc.read_user_chat(admin.user_id, member.user_id,
                             reason="abuse report 42",
                             disclosure_ack=True)
    assert out["messages"][0]["text"] == "private chat text"
    assert out["audited"] and "private by default" in out["disclosure"]
    logs = svc.list_logs(owner.user_id, action="chat.admin_read")
    assert logs and logs[0]["actor_id"] == admin.user_id
    assert "abuse report 42" in logs[0]["detail"]


def test_logs_filter_and_export(env):
    _store, svc, owner, admin, member = env
    svc.suspend(admin.user_id, member.user_id)
    svc.unsuspend(admin.user_id, member.user_id)
    rows = svc.list_logs(owner.user_id, action="user.suspend",
                         target_id=member.user_id)
    assert len(rows) == 1
    csv_data = svc.export_logs(owner.user_id, fmt="csv").decode()
    assert "user.suspend" in csv_data and csv_data.startswith("id,ts,")
    json_data = svc.export_logs(owner.user_id, fmt="json").decode()
    assert "logs.export" in json_data or "user.unsuspend" in json_data
    with pytest.raises(AdminError):
        svc.export_logs(member.user_id)


def test_owner_recovery_drill_and_recover(env):
    store, svc, owner, _admin, member = env
    codes = svc.create_recovery_codes(owner.user_id)["codes"]
    assert len(codes) == 8
    assert svc.recovery_drill(owner.user_id, codes[0]) == {
        "valid": True, "consumed": False}
    # drill did not consume: the same code still recovers
    token = store.create_session(owner.user_id)
    out = svc.recover_owner("owner@x.com", codes[0], "recovered-pass-1")
    assert out["sessions_revoked"] == 1
    assert store.session_valid(token) is None
    assert store.check_password("owner@x.com", "recovered-pass-1")
    with pytest.raises(AdminError):                    # code single-use
        svc.recover_owner("owner@x.com", codes[0], "recovered-pass-2")
    with pytest.raises(AdminError):                    # member: no codes
        svc.create_recovery_codes(member.user_id)
