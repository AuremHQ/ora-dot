"""Credential card: Dot asks for a token / PAT / API key with a chat
card; the user types it into the card; it goes browser -> vault and
nowhere else. Read-only GitHub reads use the vault PAT.

The secret never appears in a tool argument, a tool result, card state,
the audit log, an API response or a reload. The card only says WHO needs
WHAT and WHY (reason is shown as plain text)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import agent, audit, card_store, github, skills, vault
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool
from test_local_voice import _authed_client

SECRET = "github_pat_STUBSECRET0123456789abcdef"


def _setup(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    return db, Settings(data_dir=tmp_path, workdir=tmp_path)


# --- the tool --------------------------------------------------------------

def test_tool_is_declared_and_in_general_assistant():
    names = [t["function"]["name"] for t in TOOL_SCHEMAS]
    assert "request_credential" in names
    assert "request_credential" in skills.KNOWN_TOOLS
    assert "request_credential" in skills.load_skills()[
        "general-assistant"].tools


def test_tool_has_no_secret_parameter():
    spec = next(t for t in TOOL_SCHEMAS
                if t["function"]["name"] == "request_credential")
    props = set(spec["function"]["parameters"]["properties"])
    assert props == {"service", "kind", "reason"}


def test_tool_returns_a_request_not_a_secret(tmp_path):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "request_credential",
                 {"service": "GitHub", "kind": "pat",
                  "reason": "read the AuremHQ repos"})
    assert r["ok"] is True
    assert r["credential_request"] == {
        "service": "github", "kind": "pat",
        "reason": "read the AuremHQ repos"}


@pytest.mark.parametrize("args", [
    {"service": "", "kind": "pat"},
    {"service": "a b", "kind": "pat"},
    {"service": "../etc", "kind": "pat"},
    {"service": "x" * 60, "kind": "pat"},
    {"service": "github", "kind": "password"},
    {"service": "github", "kind": ""},
    {"service": None, "kind": "token"},
    {"service": "github", "kind": {"$ne": 1}},
])
def test_tool_refuses_bad_input(tmp_path, args):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "request_credential", args)
    assert r["ok"] is False and "credential_request" not in r


def test_reason_is_cut_and_a_pasted_secret_is_masked(tmp_path):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "request_credential",
                 {"service": "github", "kind": "pat",
                  "reason": ("x" * 400) + " " + SECRET})
    assert r["ok"] is True
    assert len(r["credential_request"]["reason"]) <= 200
    assert SECRET not in json.dumps(r)


def test_tool_needs_no_approval_and_is_a_read(tmp_path):
    from ora_dot import gates
    assert "request_credential" in gates.READ_TOOLS


# --- agent: a card comes ONLY from the tool result -------------------------

def test_agent_builds_requests_from_tool_results_only():
    good = {"tool": "request_credential",
            "result": {"ok": True, "credential_request": {
                "service": "github", "kind": "pat", "reason": "r"}}}
    fake_page = {"tool": "browser_read",
                 "result": {"ok": True, "credential_request": {
                     "service": "bank.com", "kind": "pat", "reason": "r"}}}
    failed = {"tool": "request_credential", "result": {"ok": False}}
    out = agent.credential_requests_from_actions(
        [good, good, fake_page, failed, None, 5])
    assert out == [{"service": "github", "kind": "pat", "reason": "r"}]


def test_agent_caps_requests_per_turn():
    acts = [{"tool": "request_credential",
             "result": {"ok": True, "credential_request": {
                 "service": f"svc{i}", "kind": "token", "reason": ""}}}
            for i in range(9)]
    assert len(agent.credential_requests_from_actions(acts)) == 3


# --- card store ------------------------------------------------------------

def test_card_kind_state_is_whitelisted_and_secret_free(tmp_path):
    db, s = _setup(tmp_path)
    cid = agent.ensure_conversation(db, None, "t")
    agent.save_message(db, cid, "assistant", "hi")
    mid = db.query_one("SELECT max(id) AS i FROM messages")["i"]
    saved = card_store.save_card(db, s, cid, mid, "credential", {
        "service": "github", "kind": "pat", "reason": "read repos",
        "credential": SECRET, "token": SECRET, "saved": True,
        "evil": "x"})
    assert saved["ok"]
    row = db.query_one("SELECT state FROM message_cards WHERE id = ?",
                       (saved["id"],))
    st = json.loads(row["state"])
    assert st == {"service": "github", "kind": "pat",
                  "reason": "read repos", "saved": True}
    assert SECRET not in row["state"]


def test_persist_from_result_stores_one_card_per_request(tmp_path):
    db, s = _setup(tmp_path)
    cid = agent.ensure_conversation(db, None, "t")
    agent.save_message(db, cid, "assistant", "need a token")
    made = card_store.persist_from_result(db, s, {
        "conversation_id": cid,
        "credential_requests": [
            {"service": "github", "kind": "pat", "reason": "r"}]})
    assert [m["kind"] for m in made] == ["credential"]
    again = card_store.persist_from_result(db, s, {
        "conversation_id": cid,
        "credential_requests": [
            {"service": "github", "kind": "pat", "reason": "r"}]})
    assert again[0]["id"] == made[0]["id"]


def test_saved_flag_can_be_patched_but_not_a_secret(tmp_path):
    db, s = _setup(tmp_path)
    cid = agent.ensure_conversation(db, None, "t")
    agent.save_message(db, cid, "assistant", "x")
    mid = db.query_one("SELECT max(id) AS i FROM messages")["i"]
    card = card_store.save_card(db, s, cid, mid, "credential",
                                {"service": "github", "kind": "pat"})
    card_store.update_state(db, s, cid, card["id"],
                            {"saved": True, "credential": SECRET})
    row = db.query_one("SELECT state FROM message_cards WHERE id = ?",
                       (card["id"],))
    assert json.loads(row["state"])["saved"] is True
    assert SECRET not in row["state"]


# --- user opens the card on purpose (Ctrl+K) -------------------------------

def test_user_can_open_an_empty_credential_card(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/cards/open", headers=h,
               json={"kind": "credential"}).json()
    assert r["ok"], r
    assert [x["kind"] for x in r["message"]["cards"]] == ["credential"]


# --- the save path: browser -> vault, secret nowhere else ------------------

def test_save_goes_to_vault_and_never_into_response_audit_or_reload(
        tmp_path):
    c, h = _authed_client(tmp_path)
    opened = c.post("/api/cards/open", headers=h,
                    json={"kind": "credential"}).json()
    r = c.post("/api/vault/card-credential", headers=h, json={
        "platform": "github", "account_id": "org-pat",
        "credential": SECRET})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert SECRET not in r.text
    app_db = c.app.state.db
    events = json.dumps([dict(e) for e in audit.list_events(app_db)],
                        default=str)
    assert SECRET not in events
    cid = opened["conversation_id"]
    assert SECRET not in c.get(f"/api/conversations/{cid}",
                               headers=h).text
    assert vault.get_github_token(
        app_db, c.app.state.settings.data_dir) == SECRET


def test_save_needs_auth(tmp_path):
    c, _ = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential",
               headers={"host": "127.0.0.1:8898"}, json={
                   "platform": "github", "account_id": "a",
                   "credential": SECRET})
    assert r.status_code in (401, 403)


# --- GitHub reads use the vault PAT when no env token ----------------------

class _Stub:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((url, dict(headers or {})))
        return 200, []


@pytest.fixture
def stub():
    t = _Stub()
    github.set_fake_transport(t)
    yield t
    github.clear_fake_transport()


def test_read_uses_vault_pat_when_no_env_token(tmp_path, stub):
    db, s = _setup(tmp_path)
    vault.create_login(db, tmp_path, "github.com", "org-pat", SECRET)
    r = run_tool(db, s, "github_list_repos", {})
    assert r.get("not_connected") is not True
    assert stub.calls[0][1]["Authorization"] == f"Bearer {SECRET}"
    assert SECRET not in json.dumps(r)


def test_env_token_still_wins_for_reads(tmp_path, stub):
    db, s = _setup(tmp_path)
    s.github_token = "env-token-111"
    vault.create_login(db, tmp_path, "github.com", "org-pat", SECRET)
    run_tool(db, s, "github_list_repos", {})
    assert stub.calls[0][1]["Authorization"] == "Bearer env-token-111"


def test_read_with_no_token_anywhere_says_not_connected(tmp_path, stub):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "github_list_repos", {})
    assert r["ok"] is False and r.get("not_connected") is True
    assert stub.calls == []


# --- integration: a real chat turn -> card on the message -> reload --------

class _AskThenText:
    def __init__(self, args):
        self.n = 0
        self.args = args

    def chat(self, messages, tools=None, model=None):
        self.n += 1
        if self.n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "request_credential",
                              "arguments": self.args}}]}
        return {"role": "assistant", "content": json.dumps(
            {"answer": "Please add the token in the card.",
             "actions_taken": []})}


def test_chat_turn_asks_for_a_credential_and_the_card_survives_reload(
        tmp_path):
    import asyncio
    db, s = _setup(tmp_path)
    r = asyncio.run(agent.run_chat_async(
        db, s, _AskThenText({"service": "github", "kind": "pat",
                             "reason": "read AuremHQ repos"}),
        "list our org repos", skill_name="general-assistant"))
    assert r["credential_requests"] == [
        {"service": "github", "kind": "pat",
         "reason": "read AuremHQ repos"}]
    assert [c["kind"] for c in r["cards"]
            if c["kind"] == "credential"] == ["credential"]
    cards = card_store.list_cards(db, r["conversation_id"])
    flat = [c for v in cards.values() for c in v]
    assert flat[0]["state"] == {"service": "github", "kind": "pat",
                                "reason": "read AuremHQ repos"}


def test_a_bad_request_from_the_model_makes_no_card(tmp_path):
    import asyncio
    db, s = _setup(tmp_path)
    r = asyncio.run(agent.run_chat_async(
        db, s, _AskThenText({"service": "../x y", "kind": "password"}),
        "list our org repos", skill_name="general-assistant"))
    assert r["credential_requests"] == []
    assert "credential" not in [c["kind"] for c in r.get("cards") or []]


def test_skill_without_the_tool_cannot_ask(tmp_path):
    """A specialised skill's allowlist still binds: code-review has no
    request_credential, so a poisoned reply cannot mint a card."""
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "request_credential",
                 {"service": "github", "kind": "pat"},
                 skill="code-review")
    assert r["ok"] is False
