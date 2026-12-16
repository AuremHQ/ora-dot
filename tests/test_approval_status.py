"""AR-4: the model can ask "what happened to approval N?" and get the
truth from the approvals table (pending / executed / failed /
cancelled). The claim guard reads the SAME source, so an approval
executed in an earlier turn backs "I ran it" and the canned
"no tool result in this turn" line stops firing on a true claim."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import claim_guard, gates, skills, tools
from ora_dot.config import Settings
from ora_dot.database import Database


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def _gate(cid="conv-1"):
    return gates.Gate.chat(run_id="run-1", conversation_id=cid)


def _card(db, s, name, content="x", cid="conv-1"):
    r = tools.run_tool(db, s, "write_file",
                       {"path": str(name), "content": content},
                       gate=_gate(cid))
    return r["approval_id"]


def _approve(db, s, aid):
    return gates.approve(
        db, s, aid,
        executor=lambda t, a: tools.run_tool(
            db, s, t, a, gate=gates.Gate(origin="approved")))


def _status(db, s, **args):
    return tools.run_tool(db, s, "approval_status", args, gate=_gate())


def test_tool_is_registered_as_read_tool():
    assert "approval_status" in gates.READ_TOOLS
    assert "approval_status" in skills.KNOWN_TOOLS
    assert "approval_status" in skills.load_skills()[
        "general-assistant"].tools


def test_pending_then_executed(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    r = _status(db, s, id=aid)
    assert r["ok"] is True
    assert r["approvals"][0]["status"] == "pending"
    _approve(db, s, aid)
    r = _status(db, s, id=aid)
    assert r["approvals"][0]["status"] == "executed"


def test_failed_execution_is_failed_not_executed(tmp_path):
    db, s = _ctx(tmp_path)
    blocker = tmp_path / "file"
    blocker.write_text("x")
    aid = _card(db, s, blocker / "child.txt")  # parent is a file
    _approve(db, s, aid)
    row = _status(db, s, id=aid)["approvals"][0]
    assert row["status"] == "failed"
    assert row["error"]


def test_rejected_is_cancelled(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    gates.reject(db, aid)
    assert _status(db, s, id=aid)["approvals"][0]["status"] == "cancelled"


def test_list_is_scoped_to_this_conversation(tmp_path):
    db, s = _ctx(tmp_path)
    mine = _card(db, s, tmp_path / "a.txt", cid="conv-1")
    other = _card(db, s, tmp_path / "b.txt", cid="conv-2")
    ids = {a["id"] for a in _status(db, s)["approvals"]}
    assert mine in ids and other not in ids
    # asking for another chat's card by id gives nothing
    r = _status(db, s, id=other)
    assert r["ok"] is False or r["approvals"] == []


def test_bad_id_inputs(tmp_path):
    db, s = _ctx(tmp_path)
    for bad in ("1 OR 1=1", -1, 10**18, None, [1], {"$ne": 1}, 1.5):
        r = _status(db, s, id=bad) if bad is not None else _status(db, s)
        assert isinstance(r, dict) and "ok" in r


def test_result_text_is_masked(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    _approve(db, s, aid)
    db.execute(
        "UPDATE approvals SET result_json = ? WHERE id = ?",
        ('{"ok": true, "stdout": "token ghp_' + "a1B2c3D4" * 5 + '"}', aid))
    r = _status(db, s, id=aid)
    assert "a1B2c3D4" not in str(r)


def test_claim_guard_accepts_prior_turn_approval(tmp_path):
    """The false positive: shell approved in turn 1, in turn 2 the
    model calls approval_status and says "I ran it" — that must stand."""
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    _approve(db, s, aid)
    res = _status(db, s, id=aid)
    actions = [{"tool": "approval_status", "args": {"id": aid},
                "result": res}]
    out, _ = claim_guard.verify_reply("I wrote the file.", actions)
    assert "I did not do that" not in out


def test_claim_guard_still_rejects_when_failed_or_pending(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")  # still pending
    res = _status(db, s, id=aid)
    actions = [{"tool": "approval_status", "args": {"id": aid},
                "result": res}]
    out, _ = claim_guard.verify_reply("I wrote the file.", actions)
    assert "I did not do that" in out


def test_status_tool_alone_does_not_back_other_claims(tmp_path):
    db, s = _ctx(tmp_path)
    res = _status(db, s)
    actions = [{"tool": "approval_status", "args": {}, "result": res}]
    out, _ = claim_guard.verify_reply("I deleted the file.", actions)
    assert "I did not do that" in out
