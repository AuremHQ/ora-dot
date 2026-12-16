"""Sidebar v3, Chunk 0 — chat cards persist and come back on reload.

A card is saved against its assistant message, versioned, size-capped and
secret-masked; a vault card keeps NAMES only. On reload each message
carries its cards with their last state; a card that was still "running"
when the app went away comes back marked interrupted (stale), never as a
live-looking run."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, card_store
from ora_dot.config import Settings
from ora_dot.database import Database

SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def env(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir(exist_ok=True)
    return db, s


def chat(db, cid="c1"):
    now = "2026-12-15T00:00:00+00:00"
    db.execute("INSERT INTO conversations (id, title, created_at, "
               "updated_at) VALUES (?, ?, ?, ?)", (cid, "t", now, now))
    agent.save_message(db, cid, "user", "do a thing")
    agent.save_message(db, cid, "assistant", "ok")
    return [m["id"] for m in agent.get_history_with_ids(db, cid)]


# ---- save + reload --------------------------------------------------------------

def test_a_card_comes_back_with_its_state(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    r = card_store.save_card(db, s, "c1", a, "browser", {
        "task": "open example.com", "run_id": 7, "status": "running",
        "last_step": {"turn": 3, "tool": "browser_open", "what": "opened"}})
    assert r["ok"]
    got = card_store.list_cards(db, "c1")[a][0]
    assert got["kind"] == "browser" and got["v"] == card_store.CARD_VERSION
    assert got["state"]["run_id"] == 7
    assert got["state"]["last_step"]["turn"] == 3


def test_cards_are_grouped_by_message_in_order(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {"task": "t"})
    card_store.save_card(db, s, "c1", a, "failure", {"failure": {
        "kind": "ollama_down", "title": "down", "detail": "d",
        "safe": "s"}})
    kinds = [c["kind"] for c in card_store.list_cards(db, "c1")[a]]
    assert kinds == ["browser", "failure"]


@pytest.mark.parametrize("kind", ["", "evil", None, 5, "BROWSER"])
def test_unknown_kinds_are_refused(tmp_path, kind):
    db, s = env(tmp_path)
    _u, a = chat(db)
    assert card_store.save_card(db, s, "c1", a, kind, {})["ok"] is False


def test_a_message_from_another_chat_is_refused(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db, "c1")
    chat(db, "c2")
    assert card_store.save_card(db, s, "c2", a, "browser", {})["ok"] is False
    assert card_store.save_card(db, s, "c1", 99999, "browser", {})[
        "ok"] is False


def test_state_must_be_a_small_object(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    assert card_store.save_card(db, s, "c1", a, "browser",
                                "not a dict")["ok"] is False
    big = {"task": "x" * 100000}
    r = card_store.save_card(db, s, "c1", a, "browser", big)
    assert r["ok"] and len(card_store.list_cards(db, "c1")[a][0][
        "state"]["task"]) <= 500


def test_unknown_state_keys_are_dropped(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {
        "task": "t", "password": "hunter2", "__proto__": {"x": 1}})
    st = card_store.list_cards(db, "c1")[a][0]["state"]
    assert "password" not in st and "__proto__" not in st


def test_secrets_never_reach_the_store(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {
        "task": f"login with {SECRET}", "summary": f"token {SECRET}"})
    raw = json.dumps(db.query("SELECT state FROM message_cards")[0]["state"])
    assert SECRET not in raw
    assert SECRET not in json.dumps(card_store.list_cards(db, "c1"))


def test_a_vault_card_keeps_names_only(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "vault", {
        "names": ["github", "gmail"], "value": "s3cret",
        "password": "hunter2", "secret": SECRET, "totp": "123456"})
    st = card_store.list_cards(db, "c1")[a][0]["state"]
    assert st == {"names": ["github", "gmail"]}
    raw = str(db.query("SELECT state FROM message_cards")[0]["state"])
    for bad in ("s3cret", "hunter2", SECRET, "123456"):
        assert bad not in raw


def test_vault_names_are_capped_and_typed(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "vault", {
        "names": [f"n{i}" for i in range(500)] + [5, None, {"a": 1}]})
    names = card_store.list_cards(db, "c1")[a][0]["state"]["names"]
    assert len(names) <= 50 and all(isinstance(n, str) for n in names)


# ---- button state: pending -> approved -------------------------------------------

def test_button_state_updates_and_survives_reload(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "task": "t", "status": "awaiting_approval",
        "approval": {"id": 4, "state": "pending"}})["id"]
    r = card_store.update_state(db, s, "c1", cid, {
        "approval": {"id": 4, "state": "approved"}, "status": "running"})
    assert r["ok"]
    st = card_store.list_cards(db, "c1")[a][0]["state"]
    assert st["approval"] == {"id": 4, "state": "approved"}
    assert st["status"] == "running" and st["task"] == "t"


def test_an_approval_cannot_go_backwards_or_be_invented(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "approval": {"id": 4, "state": "approved"}})["id"]
    card_store.update_state(db, s, "c1", cid, {
        "approval": {"id": 4, "state": "pending"}})
    st = card_store.list_cards(db, "c1")[a][0]["state"]
    assert st["approval"]["state"] == "approved"
    card_store.update_state(db, s, "c1", cid, {
        "approval": {"id": 4, "state": "launch-missiles"}})
    assert card_store.list_cards(db, "c1")[a][0]["state"][
        "approval"]["state"] == "approved"


def test_update_checks_the_chat_and_the_card(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db, "c1")
    chat(db, "c2")
    cid = card_store.save_card(db, s, "c1", a, "browser", {"task": "t"})["id"]
    assert card_store.update_state(db, s, "c2", cid, {"status": "x"})[
        "ok"] is False
    assert card_store.update_state(db, s, "c1", 9999, {"status": "x"})[
        "ok"] is False
    assert card_store.update_state(db, s, "c1", cid, "no")["ok"] is False


# ---- stale running cards -----------------------------------------------------------

def _at(db, cid, ts):
    db.execute("UPDATE message_cards SET updated_at = ? WHERE id = ?",
               (ts, cid))


def test_a_running_card_left_behind_comes_back_interrupted(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "task": "t", "run_id": 2, "status": "running"})["id"]
    _at(db, cid, "2026-12-15T00:00:00+00:00")
    later = "2026-12-15T01:00:00+00:00"
    got = card_store.list_cards(db, "c1", now=later)[a][0]
    assert got["stale"] is True
    assert got["state"]["status"] == "interrupted"
    assert got["state"]["last_status"] == "running"
    assert got["state"]["run_id"] == 2          # so it can be re-checked


def test_a_fresh_running_card_is_not_stale(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "status": "running"})["id"]
    _at(db, cid, "2026-12-15T00:00:00+00:00")
    got = card_store.list_cards(db, "c1", now="2026-12-15T00:01:00+00:00")
    assert got[a][0]["stale"] is False
    assert got[a][0]["state"]["status"] == "running"


@pytest.mark.parametrize("status", ["done", "stopped", "failed",
                                    "needs_user", "cancelled"])
def test_finished_cards_are_never_stale(tmp_path, status):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "status": status})["id"]
    _at(db, cid, "2020-01-01T00:00:00+00:00")
    got = card_store.list_cards(db, "c1")[a][0]
    assert got["stale"] is False and got["state"]["status"] == status


def test_a_card_with_a_pending_approval_and_no_run_goes_stale_too(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "status": "awaiting_approval"})["id"]
    _at(db, cid, "2026-12-15T00:00:00+00:00")
    got = card_store.list_cards(db, "c1", now="2026-12-16T00:00:00+00:00")
    assert got[a][0]["stale"] is True


def test_bad_timestamps_do_not_crash_the_listing(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "status": "running"})["id"]
    _at(db, cid, "not-a-time")
    assert card_store.list_cards(db, "c1")[a]


# ---- turning a chat result into cards ------------------------------------------------

def result(**over):
    r = {"conversation_id": "c1", "reply": "ok", "browser_agent_offer": None,
         "browser_agent_run_id": None, "browser_agent_task": None,
         "needs_setup": [], "failure": None}
    r.update(over)
    return r


def test_an_offer_becomes_a_browser_card(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.persist_from_result(db, s, result(
        browser_agent_offer={"task": "open example.com"}))
    c = card_store.list_cards(db, "c1")[a][0]
    assert c["kind"] == "browser" and c["state"]["offered"] is True
    assert c["state"]["task"] == "open example.com"


def test_a_started_run_becomes_a_browser_card_with_its_id(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.persist_from_result(db, s, result(
        browser_agent_run_id=12, browser_agent_task="find prices"))
    st = card_store.list_cards(db, "c1")[a][0]["state"]
    assert st["run_id"] == 12 and st["task"] == "find prices"
    assert st["status"] == "running"


def test_a_failure_card_keeps_the_fields_the_ui_renders(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    f = {"kind": "ollama_down", "title": "Ollama is not answering",
         "detail": "connection refused", "safe": "Nothing was changed.",
         "ollama_url": "http://localhost:11434", "prompt": "hi",
         "attempts": 2}
    card_store.persist_from_result(db, s, result(failure=f))
    got = card_store.list_cards(db, "c1")[a][0]["state"]["failure"]
    assert got == f


def test_a_failure_card_never_stores_a_secret(tmp_path):
    db, s = env(tmp_path)
    _u, _a = chat(db)
    card_store.persist_from_result(db, s, result(failure={
        "kind": "x", "title": "t", "detail": f"key {SECRET}",
        "safe": "s", "prompt": f"use {SECRET}"}))
    assert SECRET not in json.dumps(card_store.list_cards(db, "c1"))


def test_a_failure_and_needs_setup_become_cards(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.persist_from_result(db, s, result(
        failure={"kind": "ollama_down", "title": "Ollama is not running",
                 "detail": "refused", "safe": "Nothing changed.",
                 "prompt": "hi", "attempts": 1},
        needs_setup=[{"service": "gmail", "label": "Connect Gmail",
                      "section": "connectors"}]))
    kinds = sorted(c["kind"] for c in card_store.list_cards(db, "c1")[a])
    assert kinds == ["failure", "needs_setup"]


def test_a_plain_reply_makes_no_card(tmp_path):
    db, s = env(tmp_path)
    chat(db)
    card_store.persist_from_result(db, s, result())
    assert card_store.list_cards(db, "c1") == {}


def test_temporary_chats_store_nothing(tmp_path):
    db, s = env(tmp_path)
    chat(db)
    card_store.persist_from_result(db, s, result(
        conversation_id="tmp-abc", browser_agent_run_id=3))
    assert db.query("SELECT id FROM message_cards") == []


def test_the_same_result_twice_does_not_double_the_card(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    r = result(browser_agent_run_id=12, browser_agent_task="t")
    card_store.persist_from_result(db, s, r)
    card_store.persist_from_result(db, s, r)
    assert len(card_store.list_cards(db, "c1")[a]) == 1


def test_persisting_never_raises(tmp_path):
    db, s = env(tmp_path)
    for junk in (None, {}, {"conversation_id": None}, {"conversation_id":
                                                       "nope"}, "x"):
        card_store.persist_from_result(db, s, junk)


def test_the_chat_wrapper_persists_cards_after_a_turn(tmp_path, monkeypatch):
    import asyncio
    db, s = env(tmp_path)
    chat(db)

    async def core(*a, **k):
        return result(browser_agent_run_id=5, browser_agent_task="t")
    monkeypatch.setattr(agent, "_run_chat_async_core", core)
    out = asyncio.run(agent.run_chat_async(db, s, object(), "hi",
                                           conversation_id="c1"))
    assert out["browser_agent_run_id"] == 5
    assert card_store.list_cards(db, "c1")


def test_the_wrapper_skips_cards_for_non_persisted_turns(tmp_path,
                                                         monkeypatch):
    import asyncio
    db, s = env(tmp_path)
    chat(db)

    async def core(*a, **k):
        return result(browser_agent_run_id=5)
    monkeypatch.setattr(agent, "_run_chat_async_core", core)
    asyncio.run(agent.run_chat_async(db, s, object(), "hi",
                                     conversation_id="c1", persist=False))
    assert card_store.list_cards(db, "c1") == {}


# ---- lifetime ----------------------------------------------------------------------------

def test_cards_follow_their_message_when_it_is_deleted(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {"task": "t"})
    agent.truncate_from(db, "c1", a)
    assert card_store.list_cards(db, "c1") == {}
    assert db.query("SELECT id FROM message_cards") == []


def test_cards_follow_their_chat_when_it_is_deleted(tmp_path):
    from ora_dot import chat_history
    db, s = env(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {"task": "t"})
    chat_history.trash_conversation(db, "c1")
    res = chat_history.delete_conversation(db, "c1", confirm=True,
                                           confirm_again=True)
    assert res["ok"]
    assert db.query("SELECT id FROM message_cards") == []


# ---- API ---------------------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import main
    app = main.create_app()
    db, s = env(tmp_path)
    app.state.db, app.state.settings, app.state.adapter = db, s, object()
    return TestClient(app), db, s


def test_reload_returns_messages_with_their_cards(tmp_path):
    c, db, s = _client(tmp_path)
    _u, a = chat(db)
    card_store.save_card(db, s, "c1", a, "browser", {
        "task": "t", "run_id": 7, "status": "done"})
    d = c.get("/api/conversations/c1").json()
    by_id = {m["id"]: m for m in d["messages"]}
    assert by_id[a]["cards"][0]["state"]["run_id"] == 7
    assert "cards" not in by_id[_u] or by_id[_u]["cards"] == []


def test_the_state_route_updates_a_card(tmp_path):
    c, db, s = _client(tmp_path)
    _u, a = chat(db)
    cid = card_store.save_card(db, s, "c1", a, "browser", {
        "approval": {"id": 1, "state": "pending"}})["id"]
    r = c.post(f"/api/conversations/c1/cards/{cid}/state", json={
        "patch": {"approval": {"id": 1, "state": "approved"}}})
    assert r.status_code == 200 and r.json()["ok"]
    d = c.get("/api/conversations/c1").json()
    got = next(m for m in d["messages"] if m["id"] == a)["cards"][0]
    assert got["state"]["approval"]["state"] == "approved"
    bad = c.post("/api/conversations/c1/cards/9999/state", json={
        "patch": {"status": "x"}})
    assert bad.status_code == 404


# ---- a fresh turn learns its card ids (live state saving) ----------------------------

def test_persist_returns_the_card_ids_for_a_fresh_turn(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    made = card_store.persist_from_result(db, s, result(
        browser_agent_run_id=5, browser_agent_task="t"))
    assert len(made) == 1 and made[0]["kind"] == "browser"
    stored = card_store.list_cards(db, "c1")[a][0]
    assert made[0]["id"] == stored["id"]


def test_persist_twice_returns_the_same_id_not_a_second_card(tmp_path):
    db, s = env(tmp_path)
    _u, a = chat(db)
    r = result(browser_agent_offer={"task": "x"})
    one = card_store.persist_from_result(db, s, r)
    two = card_store.persist_from_result(db, s, r)
    assert one == two
    assert len(card_store.list_cards(db, "c1")[a]) == 1


def test_persist_returns_empty_for_temp_chat_and_plain_reply(tmp_path):
    db, s = env(tmp_path)
    chat(db)
    assert card_store.persist_from_result(db, s, result(conversation_id="tmp-1", browser_agent_offer={"task": "x"})) == []
    assert card_store.persist_from_result(db, s, result()) == []
    assert card_store.persist_from_result(db, s, None) == []
