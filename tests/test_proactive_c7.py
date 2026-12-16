"""Sidebar v3 chunk 7: proactive messages.

Dot speaks first in the chat when work finishes — one assistant
message with a proactive card, in the same thread, surviving reload.
Quiet hours hold it, the off-switch silences it, approvals do not
duplicate their card, and a secret-looking body is masked.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import notifications
from test_local_voice import _authed_client

HOST = {"host": "127.0.0.1:8898"}


def _chat(c, h, cid):
    return c.get(f"/api/conversations/{cid}", headers=h).json()["messages"]


def _open_chat(c, h):
    r = c.post("/api/cards/open", headers=h,
               json={"kind": "notes"}).json()
    assert r["ok"], r
    return r["conversation_id"]


def test_notify_posts_proactive_message_in_thread(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    before = len(_chat(c, h, cid))
    note = notifications.notify(
        c.app.state.db, "task", "Backup finished", "All files copied.",
        thread_id=cid, job_key="backup-1")
    assert note["id"]
    msgs = _chat(c, h, cid)
    assert len(msgs) == before + 1
    last = msgs[-1]
    assert last["role"] == "assistant"
    assert "Backup finished" in last["content"]
    assert [x["kind"] for x in last["cards"]] == ["proactive"]
    state = last["cards"][0]["state"]
    assert state["notification_id"] == note["id"]
    assert state["title"] == "Backup finished"


def test_notify_without_thread_uses_latest_chat(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    notifications.notify(c.app.state.db, "task", "Done", "ok")
    assert "Done" in _chat(c, h, cid)[-1]["content"]


def test_approval_does_not_duplicate_card(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    before = len(_chat(c, h, cid))
    notifications.notify(c.app.state.db, "approval", "Waiting", "x",
                         thread_id=cid)
    assert len(_chat(c, h, cid)) == before


def test_off_switch_posts_nothing(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    notifications.set_notifications_enabled(c.app.state.db, False)
    before = len(_chat(c, h, cid))
    out = notifications.notify(c.app.state.db, "task", "Done", "ok",
                               thread_id=cid)
    assert out.get("disabled")
    assert len(_chat(c, h, cid)) == before


def test_quiet_hours_hold_then_release_on_list(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    db = c.app.state.db
    notifications.set_quiet_hours(db, enabled=True, start="00:00",
                                  end="23:59")
    before = len(_chat(c, h, cid))
    notifications.notify(db, "task", "Held job", "later", thread_id=cid)
    assert len(_chat(c, h, cid)) == before
    notifications.set_quiet_hours(db, enabled=False)
    notifications.list_notifications(db, unread_only=True)
    msgs = _chat(c, h, cid)
    assert len(msgs) == before + 1
    assert "Held job" in msgs[-1]["content"]
    # Releasing twice must not post twice.
    notifications.list_notifications(db, unread_only=True)
    assert len(_chat(c, h, cid)) == before + 1


def test_secret_in_body_is_masked(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    notifications.notify(
        c.app.state.db, "task", "Done",
        "token=ghp_1234567890abcdefghijklmnopqrstuv", thread_id=cid)
    last = _chat(c, h, cid)[-1]
    assert "ghp_" not in last["content"]
    assert "ghp_" not in str(last["cards"])


def test_working_state_does_not_post(tmp_path):
    c, h = _authed_client(tmp_path)
    cid = _open_chat(c, h)
    before = len(_chat(c, h, cid))
    notifications.notify(c.app.state.db, "download", "Downloading",
                         "", thread_id=cid, job_state="working")
    assert len(_chat(c, h, cid)) == before
