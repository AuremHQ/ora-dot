"""Approval resume (AR-1): approving a chat card must send the result
back into the chat and start the agent's next turn on its own — the user
must not have to type "approved". A failed run takes the same road."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import agent, gates, tools
from test_local_voice import _authed_client


class _Rec:
    """Records every prompt the model gets; always answers in prose."""

    def __init__(self):
        self.prompts = []

    def chat(self, messages, tools=None, model=None):
        self.prompts.append([dict(m) for m in messages])
        return {"role": "assistant", "content": "Command ran, got it."}


@pytest.fixture(autouse=True)
def _keep_loop_alive(monkeypatch):
    """A started run lives on the app's event loop. TestClient builds a
    fresh loop per request unless it is used as a context manager, which
    would cancel the resumed turn the moment the approve call returns
    (a test-harness effect — the real server has one long-lived loop)."""
    import fastapi.testclient as tc
    opened = []
    real = tc.TestClient.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        self.__enter__()
        opened.append(self)

    monkeypatch.setattr(tc.TestClient, "__init__", init)
    yield
    for client in opened:
        client.__exit__(None, None, None)


def _setup(tmp_path):
    c, h = _authed_client(tmp_path)
    rec = _Rec()
    c.app.state.adapter = rec
    db, settings = c.app.state.db, c.app.state.settings
    cid = agent.ensure_conversation(db, None, "run a command")
    agent.save_message(db, cid, "user", "write a note")
    agent.save_message(db, cid, "assistant", "Waiting for your approval.")
    res = tools.run_tool(
        db, settings, "write_file",
        {"path": str(tmp_path / "note.txt"), "content": "hello-approved"},
        gate=gates.Gate.chat(run_id="run-ar1", conversation_id=cid))
    assert res["approval"] is not None
    return c, h, rec, db, cid, res["approval"]["id"]


def _wait_run(c, h, run_id, secs=10):
    end = time.time() + secs
    while time.time() < end:
        r = c.get(f"/api/chat/runs/{run_id}", headers=h).json()
        if r["status"] in ("done", "error", "cancelled"):
            assert r["status"] == "done", r.get("error")
            return r
        time.sleep(0.05)
    raise AssertionError("resume run never finished")


def test_approve_starts_the_next_turn_without_typing(tmp_path):
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    r = c.post(f"/api/approvals/{aid}/approve", headers=h, json={}).json()
    assert r["ok"] is True
    # the answer names the run that was started on its own
    assert r.get("resume_run_id"), r
    done = _wait_run(c, h, r["resume_run_id"])
    assert done["status"] == "done"
    # the result is in the chat as a tool message, and the model's
    # reply followed it — the user typed nothing
    msgs = agent.get_history_with_ids(db, cid)
    roles = [m["role"] for m in msgs]
    assert roles[-2:] == ["tool", "assistant"], roles
    assert "executed" in msgs[-2]["content"].lower()
    assert "note.txt" in msgs[-2]["content"]
    assert msgs[-1]["content"] == "Command ran, got it."


def test_the_model_sees_the_result_in_its_prompt(tmp_path):
    c, h, rec, _db, _cid, aid = _setup(tmp_path)
    r = c.post(f"/api/approvals/{aid}/approve", headers=h, json={}).json()
    _wait_run(c, h, r["resume_run_id"])
    last = rec.prompts[-1]
    joined = "\n".join(str(m.get("content")) for m in last)
    assert "note.txt" in joined and "executed" in joined.lower()
    # the injected note is not dressed up as something the user typed
    assert "not typed by the user" in joined.lower()


def test_a_failed_execution_is_resumed_too(tmp_path):
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    # make the write fail for sure: the "folder" is really a file
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file", encoding="utf-8")
    db.execute("UPDATE approvals SET args_json = ? WHERE id = ?",
               ('{"path": "' + str(blocker / "x.txt") +
                '", "content": "x"}', aid))
    r = c.post(f"/api/approvals/{aid}/approve", headers=h, json={}).json()
    assert r["ok"] is True and r.get("resume_run_id")
    _wait_run(c, h, r["resume_run_id"])
    note = [m for m in agent.get_history_with_ids(db, cid)
            if m["role"] == "tool"][-1]["content"]
    assert "failed" in note.lower()


def test_second_approve_click_does_not_start_a_second_turn(tmp_path):
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    first = c.post(f"/api/approvals/{aid}/approve", headers=h,
                   json={}).json()
    _wait_run(c, h, first["resume_run_id"])
    again = c.post(f"/api/approvals/{aid}/approve", headers=h,
                   json={}).json()
    assert again["ok"] is False and not again.get("resume_run_id")
    tools_n = [m for m in agent.get_history_with_ids(db, cid)
               if m["role"] == "tool"]
    assert len(tools_n) == 1


def test_reject_resumes_and_reply_lands_in_chat(tmp_path):
    # Spec change (Teji, 2026-12-17, log #106): reject ke baad bhi
    # reply aana chahiye — pehle chuppi thi.
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    r = c.post(f"/api/approvals/{aid}/reject", headers=h,
               json={"reason": "no need card just print on chat window"}
               ).json()
    assert r.get("resume_run_id"), r
    _wait_run(c, h, r["resume_run_id"])
    msgs = agent.get_history_with_ids(db, cid)
    assert [m["role"] for m in msgs][-2:] == ["tool", "assistant"]
    assert "reject" in msgs[-2]["content"].lower()
    assert "no need card" in msgs[-2]["content"]
    assert "write a note" in msgs[-2]["content"]  # asli task note me
    assert msgs[-1]["content"] == "Command ran, got it."


def test_approval_without_a_conversation_does_not_resume(tmp_path):
    c, h = _authed_client(tmp_path)
    db, settings = c.app.state.db, c.app.state.settings
    res = tools.run_tool(
        db, settings, "write_file",
        {"path": str(tmp_path / "n.txt"), "content": "x"},
        gate=gates.Gate.chat(run_id="run-x", conversation_id=None))
    r = c.post(f"/api/approvals/{res['approval']['id']}/approve",
               headers=h, json={}).json()
    assert r["ok"] is True and not r.get("resume_run_id")


def test_note_is_masked_and_short(tmp_path):
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    secret = "github_pat_STUBSECRET0123456789abcdef"
    db.execute("UPDATE approvals SET args_json = ? WHERE id = ?",
               ('{"path": "' + str(tmp_path / "s.txt") +
                '", "content": "' + secret + ("x" * 9000) + '"}', aid))
    r = c.post(f"/api/approvals/{aid}/approve", headers=h, json={}).json()
    _wait_run(c, h, r["resume_run_id"])
    note = [m for m in agent.get_history_with_ids(db, cid)
            if m["role"] == "tool"][-1]["content"]
    assert secret not in note and len(note) < 2000


def test_resume_run_persists_no_fake_user_message(tmp_path):
    c, h, _rec, db, cid, aid = _setup(tmp_path)
    r = c.post(f"/api/approvals/{aid}/approve", headers=h, json={}).json()
    _wait_run(c, h, r["resume_run_id"])
    users = [m for m in agent.get_history_with_ids(db, cid)
             if m["role"] == "user"]
    assert [m["content"] for m in users] == ["write a note"]
