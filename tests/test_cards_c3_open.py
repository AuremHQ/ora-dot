"""Sidebar v3 chunk 3: opening a Memory / Documents / Drop Inbox card in
the chat. The card is a saved assistant message, so a reload shows it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_local_voice import _authed_client

KINDS = ("memory", "documents", "inbox")


def _open(c, h, kind, cid=None):
    body = {"kind": kind}
    if cid:
        body["conversation_id"] = cid
    return c.post("/api/cards/open", headers=h, json=body)


def test_open_creates_a_conversation_and_a_saved_card_message(tmp_path):
    c, h = _authed_client(tmp_path)
    for kind in KINDS:
        r = _open(c, h, kind).json()
        assert r["ok"], r
        m = r["message"]
        assert m["role"] == "assistant" and m["content"]
        assert [x["kind"] for x in m["cards"]] == [kind]


def test_card_survives_reload(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, "memory").json()
    cid = r["conversation_id"]
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    msgs = got["messages"]
    assert [x["cards"][0]["kind"] for x in msgs if x.get("cards")] == ["memory"]


def test_open_in_an_existing_conversation_appends(tmp_path):
    c, h = _authed_client(tmp_path)
    first = _open(c, h, "memory").json()
    second = _open(c, h, "documents", first["conversation_id"]).json()
    assert second["conversation_id"] == first["conversation_id"]
    got = c.get(f"/api/conversations/{first['conversation_id']}", headers=h).json()
    assert len([m for m in got["messages"] if m.get("cards")]) == 2


def test_unknown_kind_and_unknown_conversation_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    assert _open(c, h, "vault-secrets").json()["ok"] is False
    assert _open(c, h, "memory", "nope-123").json()["ok"] is False
    # a card kind that exists for other reasons is not openable here
    assert _open(c, h, "browser").json()["ok"] is False


def test_open_needs_the_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    r = c.post("/api/cards/open", headers={"host": "127.0.0.1:8898"},
               json={"kind": "memory"})
    assert r.status_code in (401, 403)


def test_card_state_is_whitelisted_and_masked(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, "documents").json()
    cid, card = r["conversation_id"], r["message"]["cards"][0]
    up = c.post(f"/api/conversations/{cid}/cards/{card['id']}/state", headers=h,
                json={"patch": {"q": "tea", "evil": "x", "password": "hunter2"}})
    assert up.status_code == 200
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    st = next(m for m in got["messages"] if m.get("cards"))["cards"][0]["state"]
    assert st == {"q": "tea"}


def test_card_state_query_is_capped(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, "documents").json()
    cid, card = r["conversation_id"], r["message"]["cards"][0]
    c.post(f"/api/conversations/{cid}/cards/{card['id']}/state", headers=h,
           json={"patch": {"q": "z" * 5000}})
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    st = next(m for m in got["messages"] if m.get("cards"))["cards"][0]["state"]
    assert len(st["q"]) <= 100


def test_new_kinds_never_store_content(tmp_path):
    """Cards keep view state only (a search word) — never memory text,
    document text or inbox file contents."""
    from ora_dot import card_store

    for kind in KINDS:
        out = card_store._CLEAN[kind]({"q": "a", "content": "SECRET BODY",
                                       "items": [{"content": "x"}]})
        assert out == {"q": "a"}
