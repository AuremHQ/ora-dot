"""Sidebar v3 chunk 4: Notes / Secrets (names only) / Triggers cards.
Each is a saved assistant message in the chat, so a reload shows it."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import card_store
from test_local_voice import _authed_client

KINDS = ("notes", "vault", "triggers")
PASSWORD = "hunter2-CANARY-pw"
TOKEN = "github_pat_C4CANARY0123456789abcdef"


def _open(c, h, kind, cid=None):
    body = {"kind": kind}
    if cid:
        body["conversation_id"] = cid
    return c.post("/api/cards/open", headers=h, json=body)


@pytest.mark.parametrize("kind", KINDS)
def test_open_saves_a_card_message_that_survives_reload(tmp_path, kind):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, kind).json()
    assert r["ok"], r
    assert [x["kind"] for x in r["message"]["cards"]] == [kind]
    assert r["message"]["content"]
    got = c.get(f"/api/conversations/{r['conversation_id']}", headers=h).json()
    kinds = [m["cards"][0]["kind"] for m in got["messages"] if m.get("cards")]
    assert kinds == [kind]


def test_all_three_open_in_one_conversation(tmp_path):
    c, h = _authed_client(tmp_path)
    first = _open(c, h, "notes").json()
    for kind in ("vault", "triggers"):
        r = _open(c, h, kind, first["conversation_id"]).json()
        assert r["conversation_id"] == first["conversation_id"]


def test_open_needs_the_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    c.cookies.clear()
    r = c.post("/api/cards/open", headers={"host": "127.0.0.1:8898"},
               json={"kind": "notes"})
    assert r.status_code in (401, 403)


def test_cards_never_store_content(tmp_path):
    for kind in KINDS:
        out = card_store._CLEAN[kind]({
            "q": "tea", "body": "NOTE BODY", "password": PASSWORD,
            "token": TOKEN, "items": [{"content": "x"}]})
        flat = str(out)
        assert PASSWORD not in flat and TOKEN not in flat
        assert "NOTE BODY" not in flat
    assert card_store._CLEAN["notes"]({"q": "tea"}) == {"q": "tea"}
    assert card_store._CLEAN["triggers"]({"q": "tea"}) == {}


def test_notes_card_state_is_the_search_word_only(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, "notes").json()
    cid, card = r["conversation_id"], r["message"]["cards"][0]
    c.post(f"/api/conversations/{cid}/cards/{card['id']}/state", headers=h,
           json={"patch": {"q": "z" * 5000, "evil": "x"}})
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    st = next(m for m in got["messages"] if m.get("cards"))["cards"][0]["state"]
    assert set(st) == {"q"} and len(st["q"]) <= 100


# --- Secrets card: names only ----------------------------------------------

def _seed_vault(c, h):
    c.post("/api/vault", headers=h, json={
        "site": "example.com", "username": "teji", "password": PASSWORD})
    c.post("/api/vault/card-credential", headers=h, json={
        "platform": "github", "account_id": "org-pat", "credential": TOKEN})


def test_vault_names_lists_service_and_name_only(tmp_path):
    c, h = _authed_client(tmp_path)
    _seed_vault(c, h)
    r = c.get("/api/vault/names", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert {"service": "github.com", "name": "org-pat"} in body["names"]
    assert {"service": "example.com", "name": "teji"} in body["names"]
    for n in body["names"]:
        assert set(n) == {"service", "name"}
    assert PASSWORD not in r.text and TOKEN not in r.text
    assert "password" not in r.text.lower().replace("password_masked", "")


def test_vault_names_gives_the_platform_picker_data(tmp_path):
    c, h = _authed_client(tmp_path)
    body = c.get("/api/vault/names", headers=h).json()
    ids = {s["id"] for s in body["services"]}
    assert {"github", "custom"} <= ids
    for s in body["services"]:
        assert set(s) <= {"id", "name", "hint", "kind", "testable"}


def test_vault_names_needs_the_token(tmp_path):
    c, h = _authed_client(tmp_path)
    _seed_vault(c, h)
    c.cookies.clear()
    r = c.get("/api/vault/names", headers={"host": "127.0.0.1:8898"})
    assert r.status_code in (401, 403)
    assert PASSWORD not in r.text and TOKEN not in r.text


def test_vault_names_is_empty_for_a_new_vault(tmp_path):
    c, h = _authed_client(tmp_path)
    assert c.get("/api/vault/names", headers=h).json()["names"] == []


def test_vault_names_never_in_card_state(tmp_path):
    c, h = _authed_client(tmp_path)
    _seed_vault(c, h)
    r = _open(c, h, "vault").json()
    cid, card = r["conversation_id"], r["message"]["cards"][0]
    assert card["state"] == {}
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    assert PASSWORD not in str(got) and TOKEN not in str(got)


# --- Triggers card: list + Pause (the existing task API) -------------------

def test_pause_and_resume_a_trigger_through_the_task_api(tmp_path):
    c, h = _authed_client(tmp_path)
    made = c.post("/api/tasks", headers=h, json={
        "name": "watch drops", "instruction": "summarise",
        "schedule_kind": "interval", "schedule_value": "60"}).json()
    assert made["ok"], made
    tid = made["task"]["id"]
    paused = c.put(f"/api/tasks/{tid}", headers=h, json={"enabled": False}).json()
    assert paused["ok"] and paused["task"]["enabled"] is False
    listed = c.get("/api/tasks", headers=h).json()["tasks"]
    assert [t["enabled"] for t in listed if t["id"] == tid] == [False]
    back = c.put(f"/api/tasks/{tid}", headers=h, json={"enabled": True}).json()
    assert back["task"]["enabled"] is True
