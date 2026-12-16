"""Sidebar v3 chunk 2a: the Goals page needs a read-only list of saved
goals (GET /api/goals). Reads goal.json + goal-state.json under
<data>/goals/<id>/. Never writes, never follows a bad id, masks secrets."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import goal_list, goal_runner
from ora_dot.config import Settings


def _settings(tmp_path):
    return Settings(data_dir=tmp_path, workdir=tmp_path)


def _save(s, gid, status="done", goal="Build a site", steps=2, step=2, **state):
    d = Path(s.data_dir) / "goals" / gid
    d.mkdir(parents=True, exist_ok=True)
    (d / "goal.json").write_text(json.dumps({
        "goal_id": gid, "goal": goal,
        "steps": [{"id": f"s{i}", "title": f"Step {i}"} for i in range(steps)],
        "budget": {"max_steps": 10, "max_minutes": 30, "max_questions": 3},
    }), encoding="utf-8")
    st = {"goal_id": gid, "status": status, "current_step": step,
          "budget_used": {"steps": 3, "minutes": 1.5, "questions": 0},
          "paused_reason": None, "question": None, "fail_reason": None}
    st.update(state)
    (d / "goal-state.json").write_text(json.dumps(st), encoding="utf-8")
    return d


def test_empty_when_no_goals(tmp_path):
    assert goal_list.list_goals(_settings(tmp_path)) == []


def test_lists_a_saved_goal_with_the_fields_the_page_needs(tmp_path):
    s = _settings(tmp_path)
    _save(s, "g1")
    [g] = goal_list.list_goals(s)
    assert g["goal_id"] == "g1" and g["title"] == "Build a site"
    assert g["status"] == "done" and g["steps_total"] == 2 and g["current_step"] == 2
    assert g["budget"]["max_steps"] == 10 and g["budget_used"]["steps"] == 3
    assert g["active"] is False and g["updated_at"]


def test_newest_first(tmp_path):
    s = _settings(tmp_path)
    a = _save(s, "old")
    b = _save(s, "new")
    os.utime(a / "goal-state.json", (1_000_000, 1_000_000))
    os.utime(b / "goal-state.json", (2_000_000, 2_000_000))
    assert [g["goal_id"] for g in goal_list.list_goals(s)] == ["new", "old"]


def test_paused_goal_carries_its_question_and_reason(tmp_path):
    s = _settings(tmp_path)
    _save(s, "p", status="paused", paused_reason="needs_answer", question="Which folder?")
    [g] = goal_list.list_goals(s)
    assert g["status"] == "paused" and g["question"] == "Which folder?"
    assert g["paused_reason"] == "needs_answer"


def test_failed_goal_carries_its_reason(tmp_path):
    s = _settings(tmp_path)
    _save(s, "f", status="failed", fail_reason="build failed twice")
    assert goal_list.list_goals(s)[0]["fail_reason"] == "build failed twice"


def test_corrupt_and_half_written_goals_are_skipped_not_fatal(tmp_path):
    s = _settings(tmp_path)
    _save(s, "ok")
    bad = Path(tmp_path) / "goals" / "bad"
    bad.mkdir(parents=True)
    (bad / "goal-state.json").write_text("{not json", encoding="utf-8")
    only_goal = Path(tmp_path) / "goals" / "nostate"
    only_goal.mkdir(parents=True)
    (only_goal / "goal.json").write_text("{}", encoding="utf-8")
    assert [g["goal_id"] for g in goal_list.list_goals(s)] == ["ok"]


def test_folder_names_that_are_not_goal_ids_are_ignored(tmp_path):
    s = _settings(tmp_path)
    _save(s, "ok")
    (Path(tmp_path) / "goals" / "has space").mkdir(parents=True)
    (Path(tmp_path) / "goals" / ".hidden").mkdir(parents=True)
    assert [g["goal_id"] for g in goal_list.list_goals(s)] == ["ok"]


def test_symlink_out_of_the_goals_folder_is_not_followed(tmp_path):
    s = _settings(tmp_path)
    outside = Path(tmp_path) / "outside"
    _save(Settings(data_dir=outside, workdir=outside), "evil")
    (Path(tmp_path) / "goals").mkdir(exist_ok=True)
    try:
        (Path(tmp_path) / "goals" / "evil").symlink_to(outside / "goals" / "evil")
    except OSError:
        return  # no symlinks on this platform
    assert goal_list.list_goals(s) == []


def test_limit_is_clamped(tmp_path):
    s = _settings(tmp_path)
    for i in range(5):
        _save(s, f"g{i}")
    assert len(goal_list.list_goals(s, limit=2)) == 2
    assert len(goal_list.list_goals(s, limit=0)) == 1
    assert len(goal_list.list_goals(s, limit=-5)) == 1
    assert len(goal_list.list_goals(s, limit=10**9)) == 5


def test_secrets_in_text_are_masked(tmp_path):
    s = _settings(tmp_path)
    secret = "sk-" + "A1b2C3d4" * 5
    _save(s, "m", goal=f"use key {secret} to build", fail_reason=f"leaked {secret}")
    out = json.dumps(goal_list.list_goals(s))
    assert secret not in out
    assert "REDACTED" in out


def test_very_long_text_is_cut(tmp_path):
    s = _settings(tmp_path)
    _save(s, "l", goal="x" * 50_000, question="q" * 50_000)
    [g] = goal_list.list_goals(s)
    assert len(g["title"]) <= 300 and len(g["question"]) <= 500


def test_unicode_title_survives(tmp_path):
    s = _settings(tmp_path)
    _save(s, "u", goal="साइट बनाओ 🚀")
    assert goal_list.list_goals(s)[0]["title"] == "साइट बनाओ 🚀"


def test_active_flag_follows_the_live_goal(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    _save(s, "a", status="running")
    monkeypatch.setattr(goal_runner, "_ACTIVE", "a")
    assert goal_list.list_goals(s)[0]["active"] is True


def test_running_on_disk_with_nothing_live_is_marked_interrupted(tmp_path):
    s = _settings(tmp_path)
    _save(s, "r", status="running")
    g = goal_list.list_goals(s)[0]
    assert g["active"] is False and g["interrupted"] is True


# ---- API -----------------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import main
    from ora_dot.database import Database
    app = main.create_app()
    app.state.db = Database(tmp_path / "t.sqlite3")
    app.state.settings = _settings(tmp_path)
    return TestClient(app)


def test_api_lists_goals(tmp_path):
    c = _client(tmp_path)
    _save(c.app.state.settings, "g1")
    r = c.get("/api/goals")
    assert r.status_code == 200
    assert [g["goal_id"] for g in r.json()["goals"]] == ["g1"]


def test_api_limit_param_and_junk(tmp_path):
    c = _client(tmp_path)
    for i in range(3):
        _save(c.app.state.settings, f"g{i}")
    assert len(c.get("/api/goals?limit=1").json()["goals"]) == 1
    assert c.get("/api/goals?limit=abc").status_code == 422


def test_api_is_read_only_and_post_still_starts_goals(tmp_path):
    c = _client(tmp_path)
    assert c.post("/api/goals", json={"goal": {}}).status_code == 422
    before = sorted(p.name for p in (Path(tmp_path) / "goals").glob("*")) if (Path(tmp_path) / "goals").exists() else []
    c.get("/api/goals")
    after = sorted(p.name for p in (Path(tmp_path) / "goals").glob("*")) if (Path(tmp_path) / "goals").exists() else []
    assert before == after
