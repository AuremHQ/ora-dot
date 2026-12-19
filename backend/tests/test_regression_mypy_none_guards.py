"""F-02 follow-up: mypy errors fixed by turning silent None crashes into
explicit, typed errors. Each guard is pinned here so it can never regress to
an AttributeError/TypeError on None."""
from types import SimpleNamespace

import pytest
from ora_dot import mission_wire, multiuser, vault
from ora_dot.mcp_client import StdioMCPClient
from ora_dot.mission_state import MissionStateError


def test_need_state_raises_clean_error_when_no_state(tmp_path):
    store = mission_wire.StateStore(tmp_path)
    with pytest.raises(MissionStateError):
        mission_wire._need_state(store)


def test_verify_task_without_state_is_mission_error_not_typeerror(tmp_path):
    with pytest.raises(MissionStateError):
        mission_wire.verify_task(tmp_path, "t1", "s1")


def test_vault_must_rejects_none_and_passes_row():
    with pytest.raises(LookupError):
        vault._must(None)
    assert vault._must({"id": 1}) == {"id": 1}


@pytest.mark.parametrize("stored,wanted,expected", [
    (None, "", True), (None, "@bob", False), ("@Bob ", "bob", True),
    ("bob", "alice", False),
])
def test_match_username_handles_none(stored, wanted, expected):
    assert vault._match_username(stored, wanted) is expected


def _req(user):
    return SimpleNamespace(state=SimpleNamespace(user=user))


def test_multiuser_no_actor_is_not_member_and_sees_everything():
    req = _req(None)
    assert multiuser.is_member(req) is False
    assert multiuser.member_ctx_for_request(req) is None
    assert multiuser.run_visible(req, SimpleNamespace(mu_user_id="7")) is True


def test_multiuser_member_scope_unchanged():
    member = _req({"id": 7, "role": "user"})
    assert multiuser.member_ctx_for_request(member) == {
        "user_id": "7", "role": "user"}
    assert multiuser.run_visible(member, SimpleNamespace(mu_user_id="7"))
    assert not multiuser.run_visible(member, SimpleNamespace(mu_user_id="8"))
    owner = _req({"id": 1, "role": "owner"})
    assert multiuser.member_ctx_for_request(owner) is None


def test_mcp_notify_with_closed_stdin_is_silent():
    client = object.__new__(StdioMCPClient)
    client._proc = SimpleNamespace(stdin=None)
    client._notify("notifications/initialized")  # must not raise


def test_browser_agent_must_run_missing_raises(monkeypatch):
    from ora_dot import browser_agent

    monkeypatch.setattr(browser_agent, "get_run", lambda db, run_id: None)
    with pytest.raises(LookupError):
        browser_agent._must_run(None, 424242)
    monkeypatch.setattr(browser_agent, "get_run",
                        lambda db, run_id: {"id": run_id})
    assert browser_agent._must_run(None, 5) == {"id": 5}
