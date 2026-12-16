"""AR-5 (backend side): what the card needs is on the approval itself and
survives a reload; a second approve never runs the action again."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gates, tools
from ora_dot.config import Settings
from ora_dot.database import Database


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def _card(db, s, path):
    r = tools.run_tool(
        db, s, "write_file", {"path": str(path), "content": "x"},
        gate=gates.Gate.chat(run_id="r", conversation_id="c1"))
    return r["approval_id"]


def _approve(db, s, aid, calls=None):
    def ex(t, a):
        if calls is not None:
            calls.append(t)
        return tools.run_tool(db, s, t, a,
                              gate=gates.Gate(origin="approved"))
    return gates.approve(db, s, aid, executor=ex)


def test_executed_ok_card_carries_outcome_after_reload(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    _approve(db, s, aid)
    again = gates.get_approval(Database(tmp_path / "t.sqlite3"), aid, s)
    assert again["status"] == "executed"
    assert again["result_ok"] is True
    assert again["result"]["ok"] is True


def test_failed_run_is_flagged_not_ok(tmp_path):
    db, s = _ctx(tmp_path)
    blocker = tmp_path / "f"
    blocker.write_text("x")
    aid = _card(db, s, blocker / "c.txt")
    _approve(db, s, aid)
    row = gates.get_approval(db, aid, s)
    assert row["status"] == "executed"
    assert row["result_ok"] is False
    assert row["result"]["error"]


def test_second_approve_does_not_run_again(tmp_path):
    db, s = _ctx(tmp_path)
    target = tmp_path / "a.txt"
    aid = _card(db, s, target)
    calls: list = []
    first = _approve(db, s, aid, calls)
    assert first["ok"] is True and calls == ["write_file"]
    target.write_text("changed by someone else")
    second = _approve(db, s, aid, calls)
    assert second["ok"] is False
    assert "already executed" in second["error"]
    assert calls == ["write_file"]
    assert target.read_text() == "changed by someone else"


def test_approve_after_reject_is_refused(tmp_path):
    db, s = _ctx(tmp_path)
    aid = _card(db, s, tmp_path / "a.txt")
    gates.reject(db, aid)
    calls: list = []
    res = _approve(db, s, aid, calls)
    assert res["ok"] is False and calls == []
    assert not (tmp_path / "a.txt").exists()
