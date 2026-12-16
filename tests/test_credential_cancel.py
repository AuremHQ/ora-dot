"""CV-6: cancelling the credential card is graceful. First cancel: Dot
asks "bina token ke jaari rakhun ya wait karun?". Second cancel for the
same service in the same chat: the service is marked skip, the chat gets
the summary line "token missing — ye kaam skip", and that service's tools
(and a new card for it) are skipped without a call."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import audit, github
from ora_dot.gates import Gate
from ora_dot.tools import run_tool
from test_local_voice import _authed_client

SECRET = "github_pat_CANCELCANARY0123456789abcdef"


class _Fake:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers, payload=None):
        self.calls.append(url)
        return 200, []


@pytest.fixture
def fake():
    f = _Fake()
    github.set_fake_transport(f)
    yield f
    github.clear_fake_transport()


def _open(c, h):
    r = c.post("/api/cards/open", headers=h,
               json={"kind": "credential"}).json()
    return r["conversation_id"], r["message"]["cards"][0]["id"]


def _cancel(c, h, cid, card_id=None, service="github"):
    body = {"conversation_id": cid, "service": service}
    if card_id is not None:
        body["card_id"] = card_id
    return c.post("/api/credentials/cancel", headers=h, json=body)


def _messages(c, h, cid):
    return c.get(f"/api/conversations/{cid}", headers=h).json()["messages"]


def _state(c, h, cid, card):
    return next(x for m in _messages(c, h, cid)
                for x in (m.get("cards") or []) if x["id"] == card)["state"]


def _gate(cid):
    return Gate.chat(run_id="run-1", conversation_id=cid)


def test_first_cancel_asks_what_to_do(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    r = _cancel(c, h, cid, card).json()
    assert r["ok"] is True and r["cancels"] == 1 and r["skipped"] is False
    assert "bina token ke jaari rakhun ya wait karun?" in r["message"]["content"]
    assert "github" in r["message"]["content"].lower()
    last = _messages(c, h, cid)[-1]
    assert last["role"] == "assistant"
    assert "wait karun" in last["content"]


def test_second_cancel_marks_skip_and_says_so(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    r = _cancel(c, h, cid, card).json()
    assert r["cancels"] == 2 and r["skipped"] is True
    assert "token missing — ye kaam skip" in r["message"]["content"]
    row = c.app.state.db.query_one(
        "SELECT skipped FROM credential_skip WHERE conversation_id = ? "
        "AND service = ?", (cid, "github"))
    assert row["skipped"] == 1


def test_third_cancel_is_idempotent_and_adds_no_message(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    n = len(_messages(c, h, cid))
    r = _cancel(c, h, cid, card).json()
    assert r["ok"] is True and r["skipped"] is True
    assert r.get("message") is None
    assert len(_messages(c, h, cid)) == n


def test_card_state_remembers_the_cancel_across_reload(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    state = _state(c, h, cid, card)
    assert state["cancelled"] == 1 and not state.get("skipped")
    _cancel(c, h, cid, card)
    state = _state(c, h, cid, card)
    assert state["skipped"] is True


def test_skip_survives_a_restart(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    c2, _h2 = _authed_client(tmp_path)
    r = run_tool(c2.app.state.db, c2.app.state.settings,
                 "request_credential", {"service": "github", "kind": "pat"},
                 gate=_gate(cid))
    assert r["ok"] is False and r["skipped"] is True


def test_skipped_service_makes_no_new_card_and_no_call(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    ask = run_tool(app.db, app.settings, "request_credential",
                   {"service": "github", "kind": "pat"}, gate=_gate(cid))
    assert ask["ok"] is False and ask["skipped"] is True
    assert "credential_request" not in ask
    assert "token missing — ye kaam skip" in ask["error"]
    use = run_tool(app.db, app.settings, "github_list_repos", {},
                   gate=_gate(cid))
    assert use["skipped"] is True and fake.calls == []
    write = run_tool(app.db, app.settings, "github_set_repo_visibility",
                     {"repo": "x", "visibility": "private"}, gate=_gate(cid))
    assert write["skipped"] is True
    assert app.db.query("SELECT id FROM approvals") == []


def test_other_service_and_other_chat_are_not_skipped(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    other_service = run_tool(app.db, app.settings, "request_credential",
                             {"service": "openai", "kind": "api_key"},
                             gate=_gate(cid))
    assert other_service["ok"] is True
    other_chat = run_tool(app.db, app.settings, "request_credential",
                          {"service": "github", "kind": "pat"},
                          gate=_gate("some-other-chat"))
    assert other_chat["ok"] is True


def test_one_cancel_alone_does_not_skip(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    r = run_tool(app.db, app.settings, "request_credential",
                 {"service": "github", "kind": "pat"}, gate=_gate(cid))
    assert r["ok"] is True


def test_saving_a_token_lifts_the_skip(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    save = c.post("/api/vault/card-credential", headers=h, json={
        "platform": "github", "account_id": "org-pat", "credential": SECRET})
    assert save.json()["ok"] is True
    r = run_tool(app.db, app.settings, "github_list_repos", {},
                 gate=_gate(cid))
    assert not r.get("skipped")
    assert fake.calls


def test_cancel_audit_has_service_and_count_only(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    _cancel(c, h, cid, card)
    _cancel(c, h, cid, card)
    ev = [dict(e) for e in audit.list_events(c.app.state.db, limit=50)
          if e["kind"] == "credential"]
    assert {e["action"] for e in ev} >= {"cancel", "skip"}
    assert all(e["target"] == "github" for e in ev)


# --- abuse ------------------------------------------------------------------

def test_unknown_conversation_is_404(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _cancel(c, h, "no-such-chat")
    assert r.status_code == 404
    assert c.app.state.db.query("SELECT * FROM credential_skip") == []


@pytest.mark.parametrize("service", ["", "../x", "A B", "x" * 80, "<script>"])
def test_bad_service_is_rejected_and_stores_nothing(tmp_path, service):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    r = _cancel(c, h, cid, card, service=service)
    assert r.status_code in (400, 422)
    assert c.app.state.db.query("SELECT * FROM credential_skip") == []


def test_card_of_another_chat_is_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    _cid1, card1 = _open(c, h)
    cid2, _card2 = _open(c, h)
    r = _cancel(c, h, cid2, card1)
    assert r.status_code == 404
    assert c.app.state.db.query("SELECT * FROM credential_skip") == []


def test_cancel_after_the_token_was_saved_is_refused(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    c.post(f"/api/conversations/{cid}/cards/{card}/state", headers=h,
           json={"patch": {"saved": True}})
    r = _cancel(c, h, cid, card)
    assert r.json()["ok"] is False
    assert c.app.state.db.query("SELECT * FROM credential_skip") == []


def test_cancel_needs_auth(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, _card = _open(c, h)
    c.cookies.clear()
    r = c.post("/api/credentials/cancel",
               headers={"host": "127.0.0.1:8898"},
               json={"conversation_id": cid, "service": "github"})
    assert r.status_code in (401, 403)


def test_spamming_cancel_never_grows_the_chat_beyond_two_messages(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    before = len(_messages(c, h, cid))
    for _ in range(25):
        _cancel(c, h, cid, card)
    assert len(_messages(c, h, cid)) == before + 2


def test_no_secret_anywhere(tmp_path):
    c, h = _authed_client(tmp_path)
    cid, card = _open(c, h)
    r = _cancel(c, h, cid, card)
    assert SECRET not in r.text
    assert SECRET not in json.dumps(_messages(c, h, cid))
