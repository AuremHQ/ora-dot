"""Sidebar v3 chunk 2a: the playbook SCHEMA must not change when the
bots manager moves into Settings > Bots & Playbook.

Golden file: the exact key sets of the exported data. Adding, removing
or renaming a key here is a schema change and needs an ordered spec
change (HARD RULE T8: do not edit this to make a test pass).
"""
import json

from ora_dot import playbook, scheduler, skills
from ora_dot.database import Database

GOLDEN_TOP = ["automations", "bots", "format", "skills", "version"]
GOLDEN_BOT = ["id", "instructions", "job", "model", "name", "skills", "voice"]
GOLDEN_SKILL = ["description", "keywords", "name", "output_fields",
                "system_prompt", "tools"]
GOLDEN_AUTOMATION = ["bot_id", "enabled", "event_match", "instruction",
                     "name", "schedule_kind", "schedule_value",
                     "task_type", "trigger_kind"]
GOLDEN_FIELD = ["description", "name", "type"]


def _data(tmp_path):
    db = Database(tmp_path / "g.sqlite3")
    scheduler.create_task(
        db, name="Brief", instruction="Summarise", schedule_kind="daily",
        schedule_value="08:00", bot_id="coder")
    md = playbook.export_playbook(db, skills.load_skills())
    block = md.split("```json dot-playbook\n", 1)[1].split("\n```", 1)[0]
    return json.loads(block)


def test_playbook_schema_matches_golden(tmp_path):
    data = _data(tmp_path)
    assert sorted(data) == GOLDEN_TOP
    assert data["format"] == "dot-playbook"
    assert data["version"] == 1
    for bot in data["bots"]:
        assert sorted(bot) == GOLDEN_BOT
    assert data["bots"], "seeded roster must export"
    for sk in data["skills"]:
        assert sorted(sk) == GOLDEN_SKILL
        for f in sk["output_fields"]:
            assert sorted(f) == GOLDEN_FIELD
    assert data["automations"]
    for a in data["automations"]:
        assert sorted(a) == GOLDEN_AUTOMATION


def test_playbook_roundtrip_still_parses(tmp_path):
    db = Database(tmp_path / "r.sqlite3")
    md = playbook.export_playbook(db, skills.load_skills())
    parsed = playbook.parse_playbook(md)
    assert parsed.get("ok", True) is not False
