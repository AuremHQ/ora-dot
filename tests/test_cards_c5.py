"""Sidebar v3 chunk 5: Plugins + Media cards, media file list, and the
NEW use-in-chat API. Cards hold VIEW state only."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import card_store
from test_local_voice import _authed_client

KINDS = ("plugins", "media")
HOST = {"host": "127.0.0.1:8898"}


def _open(c, h, kind, cid=None):
    body = {"kind": kind}
    if cid:
        body["conversation_id"] = cid
    return c.post("/api/cards/open", headers=h, json=body)


def _media(tmp_path) -> Path:
    d = tmp_path / "media"
    d.mkdir(exist_ok=True)
    return d


@pytest.mark.parametrize("kind", KINDS)
def test_open_saves_a_card_message_that_survives_reload(tmp_path, kind):
    c, h = _authed_client(tmp_path)
    r = _open(c, h, kind).json()
    assert r["ok"], r
    assert [x["kind"] for x in r["message"]["cards"]] == [kind]
    got = c.get(f"/api/conversations/{r['conversation_id']}", headers=h).json()
    kinds = [m["cards"][0]["kind"] for m in got["messages"] if m.get("cards")]
    assert kinds == [kind]


def test_open_needs_the_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    c.cookies.clear()
    for kind in KINDS:
        r = c.post("/api/cards/open", headers=HOST, json={"kind": kind})
        assert r.status_code in (401, 403)


def test_card_state_is_view_only(tmp_path):
    out = card_store._CLEAN["plugins"]({"q": "x", "path": "/etc", "token": "T"})
    assert out == {}
    out = card_store._CLEAN["media"]({"q": "cat", "path": "/etc/passwd"})
    assert out == {"q": "cat"}


def test_media_files_lists_only_media_dir(tmp_path):
    c, h = _authed_client(tmp_path)
    m = _media(tmp_path)
    (m / "a.png").write_bytes(b"\x89PNG0000")
    (m / "b.mp4").write_bytes(b"0" * 10)
    (m / "notes.txt").write_text("not media")
    (tmp_path / "outside.png").write_bytes(b"x")
    r = c.get("/api/media/files", headers=h).json()
    names = sorted(f["name"] for f in r["files"])
    assert names == ["a.png", "b.mp4"]
    kinds = {f["name"]: f["kind"] for f in r["files"]}
    assert kinds == {"a.png": "image", "b.mp4": "video"}
    assert all(set(f) == {"name", "kind", "size", "modified"}
               for f in r["files"])
    assert str(tmp_path) not in str(r)


def test_media_files_empty_when_dir_missing(tmp_path):
    c, h = _authed_client(tmp_path)
    assert c.get("/api/media/files", headers=h).json()["files"] == []


def test_media_files_needs_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    c.cookies.clear()
    assert c.get("/api/media/files", headers=HOST).status_code in (401, 403)


def test_use_in_chat_adds_a_message_with_the_file(tmp_path):
    c, h = _authed_client(tmp_path)
    (_media(tmp_path) / "banner.png").write_bytes(b"\x89PNG0000")
    cid = _open(c, h, "media").json()["conversation_id"]
    r = c.post("/api/media/use-in-chat", headers=h,
               json={"conversation_id": cid, "name": "banner.png"}).json()
    assert r["ok"], r
    got = c.get(f"/api/conversations/{cid}", headers=h).json()
    last = got["messages"][-1]
    assert last["role"] == "user"
    assert "banner.png" in last["content"]


def test_use_in_chat_is_audited(tmp_path):
    c, h = _authed_client(tmp_path)
    (_media(tmp_path) / "a.mp3").write_bytes(b"0" * 5)
    cid = _open(c, h, "media").json()["conversation_id"]
    c.post("/api/media/use-in-chat", headers=h,
           json={"conversation_id": cid, "name": "a.mp3"})
    rows = c.app.state.db.query(
        "SELECT * FROM audit_events WHERE kind = 'media' "
        "AND action = 'use_in_chat'")
    assert len(rows) == 1


@pytest.mark.parametrize("name", [
    "../outside.png", "..\\outside.png", "/etc/passwd", "sub/a.png",
    "C:\\Windows\\x.png", "", "   ", "a.png\x00.txt", "nope.png",
    "notes.txt", "." * 3,
])
def test_use_in_chat_refuses_bad_names(tmp_path, name):
    c, h = _authed_client(tmp_path)
    m = _media(tmp_path)
    (m / "notes.txt").write_text("x")
    (tmp_path / "outside.png").write_bytes(b"x")
    cid = _open(c, h, "media").json()["conversation_id"]
    before = len(c.get(f"/api/conversations/{cid}", headers=h)
                 .json()["messages"])
    r = c.post("/api/media/use-in-chat", headers=h,
               json={"conversation_id": cid, "name": name})
    assert r.status_code in (200, 400, 422)
    assert not r.json().get("ok")
    after = len(c.get(f"/api/conversations/{cid}", headers=h)
                .json()["messages"])
    assert after == before


@pytest.mark.skipif(os.name == "nt", reason="symlink needs privileges")
def test_use_in_chat_refuses_symlink_out_of_media(tmp_path):
    c, h = _authed_client(tmp_path)
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"SECRET")
    (_media(tmp_path) / "link.png").symlink_to(secret)
    cid = _open(c, h, "media").json()["conversation_id"]
    r = c.post("/api/media/use-in-chat", headers=h,
               json={"conversation_id": cid, "name": "link.png"}).json()
    assert not r["ok"]
    assert "link.png" not in [f["name"] for f in
                              c.get("/api/media/files", headers=h)
                              .json()["files"]]


def test_use_in_chat_unknown_conversation(tmp_path):
    c, h = _authed_client(tmp_path)
    (_media(tmp_path) / "a.png").write_bytes(b"x")
    r = c.post("/api/media/use-in-chat", headers=h,
               json={"conversation_id": "nope", "name": "a.png"}).json()
    assert not r["ok"]
    assert c.app.state.db.query(
        "SELECT id FROM messages WHERE content LIKE '%a.png%'") == []


def test_use_in_chat_needs_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    c.cookies.clear()
    r = c.post("/api/media/use-in-chat", headers=HOST,
               json={"conversation_id": "x", "name": "a.png"})
    assert r.status_code in (401, 403)


def test_use_in_chat_same_file_twice_adds_two_messages(tmp_path):
    c, h = _authed_client(tmp_path)
    (_media(tmp_path) / "a.png").write_bytes(b"x")
    cid = _open(c, h, "media").json()["conversation_id"]
    for _ in range(2):
        assert c.post("/api/media/use-in-chat", headers=h,
                      json={"conversation_id": cid,
                            "name": "a.png"}).json()["ok"]
    msgs = c.get(f"/api/conversations/{cid}", headers=h).json()["messages"]
    assert sum(1 for m in msgs if m["role"] == "user") == 2
