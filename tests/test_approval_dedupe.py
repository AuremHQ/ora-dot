"""AR-2: one (tool + exact args) in one chat = one pending card. A model
that fires the same command again gets the existing card back, not a new
one — so the user's click always lands on the card that matters and a
mutating command can never be queued twice."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gates, tools
from ora_dot.config import Settings
from ora_dot.database import Database


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def _fire(db, settings, args, cid="conv-1", tool="write_file"):
    return tools.run_tool(
        db, settings, tool, args,
        gate=gates.Gate.chat(run_id="run-1", conversation_id=cid))


def _count(db, status="pending"):
    return db.query_one(
        "SELECT COUNT(*) AS n FROM approvals WHERE status = ?",
        (status,))["n"]


def test_same_command_three_times_makes_one_card(tmp_path):
    db, s = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    first = _fire(db, s, args)
    second = _fire(db, s, args)
    third = _fire(db, s, args)
    assert _count(db) == 1
    assert first["approval_id"] == second["approval_id"] == third["approval_id"]
    assert not first.get("already_pending")
    for dup in (second, third):
        assert dup["already_pending"] is True
        assert dup["ok"] is False
        assert "already pending" in dup["error"].lower()
        assert "needs approval" in dup["error"].lower()


def test_approving_the_one_card_executes_once(tmp_path):
    db, s = _ctx(tmp_path)
    target = tmp_path / "a.txt"
    args = {"path": str(target), "content": "x"}
    ids = {_fire(db, s, args)["approval_id"] for _ in range(3)}
    assert len(ids) == 1
    done = gates.approve(
        db, s, ids.pop(),
        executor=lambda t, a: tools.run_tool(
            db, s, t, a, gate=gates.Gate(origin="approved")))
    assert done["ok"] is True and target.read_text() == "x"
    assert _count(db, "executed") == 1


def test_different_args_get_their_own_card(tmp_path):
    db, s = _ctx(tmp_path)
    _fire(db, s, {"path": str(tmp_path / "a.txt"), "content": "x"})
    _fire(db, s, {"path": str(tmp_path / "a.txt"), "content": "y"})
    _fire(db, s, {"path": str(tmp_path / "b.txt"), "content": "x"})
    assert _count(db) == 3


def test_one_card_per_turn_second_tool_is_refused(tmp_path):
    # Spec C (2026-12-17): ek turn me max 1 naya pending card. The
    # same gate object is one turn, so a second, different mutating
    # call in that turn opens no card; the next turn (fresh gate)
    # asks normally.
    db, s = _ctx(tmp_path)
    gate = gates.Gate.chat(run_id="run-1", conversation_id="conv-1")
    first = tools.run_tool(
        db, s, "write_file",
        {"path": str(tmp_path / "a.txt"), "content": "x"}, gate=gate)
    assert first["approval_id"]
    second = tools.run_tool(
        db, s, "write_file",
        {"path": str(tmp_path / "b.txt"), "content": "y"}, gate=gate)
    assert second["ok"] is False
    assert second["refused_by"] == "one-card-per-turn"
    assert "approval_id" not in second
    assert _count(db) == 1
    assert not (tmp_path / "b.txt").exists()
    nxt = _fire(db, s, {"path": str(tmp_path / "b.txt"), "content": "y"})
    assert nxt["approval_id"] != first["approval_id"]
    assert _count(db) == 2


def test_arg_order_does_not_matter(tmp_path):
    db, s = _ctx(tmp_path)
    p = str(tmp_path / "a.txt")
    _fire(db, s, {"path": p, "content": "x"})
    again = _fire(db, s, {"content": "x", "path": p})
    assert again["already_pending"] is True and _count(db) == 1


def test_another_chat_gets_its_own_card(tmp_path):
    db, s = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    _fire(db, s, args, cid="conv-1")
    other = _fire(db, s, args, cid="conv-2")
    assert not other.get("already_pending") and _count(db) == 2


def test_after_a_reject_the_same_command_asks_no_new_card(tmp_path):
    # Spec change (Teji, 2026-12-17): user ne abhi mana kiya hai —
    # wahi exact command is chat me dobara card nahi kholta.
    db, s = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    first = _fire(db, s, args)
    gates.reject(db, first["approval_id"])
    again = _fire(db, s, args)
    assert not again.get("already_pending")
    assert "approval" not in again
    assert again["already_rejected"] is True
    assert again["approval_id"] == first["approval_id"]
    assert _count(db, "pending") == 0


def test_shell_and_delete_are_deduped_too(tmp_path):
    db, s = _ctx(tmp_path)
    for tool, args in (("shell", {"command": "touch made-by-test.txt"}),
                       ("delete_file", {"path": str(tmp_path / "gone.txt")})):
        (tmp_path / "gone.txt").write_text("x")
        a = _fire(db, s, args, tool=tool)
        b = _fire(db, s, args, tool=tool)
        assert a["approval_id"] == b["approval_id"], tool
        assert b["already_pending"] is True


def test_the_duplicate_carries_the_existing_card_for_the_ui(tmp_path):
    db, s = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    first = _fire(db, s, args)
    dup = _fire(db, s, args)
    assert dup["approval"]["id"] == first["approval"]["id"]
    assert dup["approval"]["status"] == "pending"


def test_a_decided_card_is_not_matched_as_pending(tmp_path):
    db, s = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    first = _fire(db, s, args)
    gates.approve(
        db, s, first["approval_id"],
        executor=lambda t, a: tools.run_tool(
            db, s, t, a, gate=gates.Gate(origin="approved")))
    again = _fire(db, s, args)
    # already executed in this run: the existing replay rule applies,
    # it is not "already pending"
    assert not again.get("already_pending")
