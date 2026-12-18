"""AUTONOMY PACK A1 fixtures 12+13 (permanent).

12: auto-save artifact + ledger + undo; PERSONAL memory gated raha.
13: undo-drill: one-tap undo -> pre-op state verified restore.
Plus: chat-only pin, kill-switch pause, soft-undo window prune,
end-report auto-saved list (chhupa save = violation).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ora_dot.autonomy_save import (
    AutoSaveLane,
    ChatOnlyError,
    LanePausedError,
    PersonalDataGatedError,
)

T0 = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)


def make_lane(tmp_path: Path, killed: bool = False) -> AutoSaveLane:
    return AutoSaveLane(tmp_path, kill_switch=lambda: killed, now=lambda: T0)


def test_fixture12_artifact_auto_saved_with_ledger_and_undo_ref(tmp_path):
    lane = make_lane(tmp_path)
    entry = lane.save_artifact("task-1", "report.md", "# hello", kind="report")
    saved = Path(entry["path"])
    assert saved.read_text() == "# hello"
    assert "task-1" in str(saved)
    assert entry["op"] == "auto-save"
    assert entry["artifact_id"]
    assert entry["undo_ref"]
    assert entry["time"]
    ledger = lane.ledger_entries()
    assert len(ledger) == 1
    assert ledger[0]["artifact_id"] == entry["artifact_id"]
    # ledger secret-free: content kabhi ledger me nahi
    assert "# hello" not in str(ledger)


@pytest.mark.parametrize("kind", ["memory", "note", "contact", "personal"])
def test_fixture12_personal_data_auto_save_banned(tmp_path, kind):
    lane = make_lane(tmp_path)
    with pytest.raises(PersonalDataGatedError):
        lane.save_artifact("task-1", "x.md", "secret-ish", kind=kind)
    assert lane.ledger_entries() == []


def test_chat_reply_never_auto_saved(tmp_path):
    lane = make_lane(tmp_path)
    with pytest.raises(ChatOnlyError):
        lane.save_artifact("task-1", "reply.md", "jawab", kind="chat_reply")
    assert lane.ledger_entries() == []


def test_kill_switch_pauses_lane(tmp_path):
    lane = make_lane(tmp_path, killed=True)
    with pytest.raises(LanePausedError):
        lane.save_artifact("task-1", "report.md", "x", kind="report")


def test_fixture13_undo_drill_restores_pre_op_state(tmp_path):
    lane = make_lane(tmp_path)
    first = lane.save_artifact("task-1", "out.txt", "v1", kind="output")
    second = lane.save_artifact("task-1", "out.txt", "v2", kind="output")
    assert Path(second["path"]).read_text() == "v2"
    # dry-run pehle verify, file nahi badalti
    check = lane.undo(second["artifact_id"], dry_run=True)
    assert check["ok"] is True
    assert Path(second["path"]).read_text() == "v2"
    # asal undo: v1 wapas, verified
    done = lane.undo(second["artifact_id"])
    assert done["ok"] is True and done["verified"] is True
    assert Path(second["path"]).read_text() == "v1"
    # pehle save ka undo: file gayab (pre-op state = nahi thi)
    lane.undo(first["artifact_id"])
    assert not Path(first["path"]).exists()


def test_end_report_lists_every_auto_save(tmp_path):
    lane = make_lane(tmp_path)
    lane.save_artifact("task-1", "a.md", "a", kind="report")
    lane.save_artifact("task-1", "b.png", b"\x89PNG", kind="screenshot")
    lane.save_artifact("task-2", "c.md", "c", kind="report")
    report = lane.end_report("task-1")
    names = [item["name"] for item in report["auto_saved"]]
    assert names == ["a.md", "b.png"]


def test_soft_undo_window_prune_after_24h_with_digest_line(tmp_path):
    lane = make_lane(tmp_path)
    lane.save_artifact("task-1", "out.txt", "v1", kind="output")
    second = lane.save_artifact("task-1", "out.txt", "v2", kind="output")
    snap = Path(second["snapshot_ref"])
    assert snap.exists()
    lines = lane.prune(now=T0 + timedelta(hours=25))
    assert not snap.exists()  # hard-delete soft-undo window ke baad
    assert any("prune" in line for line in lines)
    # window ke andar prune kuch nahi karta
    lane2 = make_lane(tmp_path / "fresh")
    lane2.save_artifact("t", "o.txt", "1", kind="output")
    e2 = lane2.save_artifact("t", "o.txt", "2", kind="output")
    assert lane2.prune(now=T0 + timedelta(hours=1)) == []
    assert Path(e2["snapshot_ref"]).exists()
