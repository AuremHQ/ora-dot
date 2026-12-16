"""Per-bot custom skill/plugin file (Dec 16): in the bot editor the
user adds their own skill file (.md/.txt/.json) to ONE bot. It is
stored on that bot only, injected into that bot's prompt only, and
never executed as code. Saving a new/changed file goes through the
SkillSpector scan gate (api layer) — these tests cover storage,
validation and the prompt block; the scan wiring is asserted by
source check like other partial-tree lanes.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import bots
from ora_dot.database import Database

SKILL_MD = {
    "name": "proofchain",
    "filename": "PROOFCHAIN.md",
    "content": "# PROOFCHAIN\nHar claim ka proof do, bina proof done mat bolo.",
}


def test_create_bot_with_custom_skill_stores_on_that_bot_only(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    result = bots.create_bot(
        db, "Refiner", skills=["general-assistant"],
        skill_names={"general-assistant"},
        custom_skills=[SKILL_MD])
    assert result["ok"], result
    bot = result["bot"]
    assert bot["custom_skills"] == [SKILL_MD]
    # Other bots do not get it.
    for other in bots.list_bots(db):
        if other["id"] != bot["id"]:
            assert other["custom_skills"] == [], other["id"]
    # Round-trip from the DB, not the create return value.
    again = bots.get_bot(db, bot["id"])
    assert again["custom_skills"] == [SKILL_MD]


def test_update_bot_add_and_remove_custom_skill(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    created = bots.create_bot(db, "Refiner")["bot"]
    updated = bots.update_bot(
        db, created["id"], custom_skills=[SKILL_MD])
    assert updated["ok"], updated
    assert updated["bot"]["custom_skills"] == [SKILL_MD]
    removed = bots.update_bot(db, created["id"], custom_skills=[])
    assert removed["ok"], removed
    assert removed["bot"]["custom_skills"] == []
    # Untouched update keeps the stored skills.
    bots.update_bot(db, created["id"], custom_skills=[SKILL_MD])
    renamed = bots.update_bot(db, created["id"], name="Refiner2")
    assert renamed["bot"]["custom_skills"] == [SKILL_MD]


def test_custom_skill_validation_refuses_bad_files(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    bad_cases = [
        [{"name": "", "filename": "x.md", "content": "hi"}],
        [{"name": "x", "filename": "x.exe", "content": "hi"}],
        [{"name": "x", "filename": "x.md", "content": "  "}],
        [{"name": "x", "filename": "x.md", "content": "y" * 20001}],
        [SKILL_MD, SKILL_MD],  # duplicate name
        [dict(SKILL_MD, name=f"s{i}") for i in range(6)],  # too many
        [{"name": "Bad Name!", "filename": "x.md", "content": "hi"}],
        [{"name": "general-assistant", "filename": "x.md",
          "content": "hi"}],  # collides with a built-in skill
    ]
    for case in bad_cases:
        result = bots.create_bot(
            db, "Refiner", custom_skills=case,
            skill_names={"general-assistant"})
        assert not result["ok"], case
        assert result["error"]


def test_custom_skill_prompt_block_only_for_that_bot(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    bot = bots.create_bot(db, "Refiner", custom_skills=[SKILL_MD])["bot"]
    block = bots.custom_skills_block(bot)
    assert "proofchain" in block
    assert "Har claim ka proof do" in block
    assert "only for this bot" in block
    # A bot without custom skills gets no block; None is safe.
    main = bots.get_bot(db, "main")
    assert bots.custom_skills_block(main) == ""
    assert bots.custom_skills_block(None) == ""


def test_agent_and_api_wiring_source():
    root = Path(__file__).resolve().parents[1]
    agent_src = (root / "backend/ora_dot/agent.py").read_text()
    assert "custom_skills_block" in agent_src
    api_src = (root / "backend/ora_dot/api/__init__.py").read_text()
    assert "custom_skills" in api_src
    # Scan gate: new/changed skill files are scanned, never bypassed.
    assert "scan_skill" in api_src
    roster = (root / "frontend/src/components/BotRoster.tsx").read_text()
    assert "Add skill" in roster
    assert "custom_skills" in roster


def test_scan_skill_windows_output_fallback(tmp_path):
    """SkillSpector 2.14 on Windows refuses --output (safe file
    output unsupported) and says omit it / redirect stdout.
    scan_skill must rerun without --output and use the stdout
    JSON report — otherwise every skill save on the PC is
    refused even with a clean scanner installed."""
    import json as _json
    import os
    import stat

    from ora_dot import plugin_loader

    fake = tmp_path / "skillspector"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "if '--output' in sys.argv:\n"
        "    print('Error: Safe file output is unsupported on this "
        "platform. For scan reports, omit --output', file=sys.stderr)\n"
        "    sys.exit(2)\n"
        "print(json.dumps({'risk_assessment': {'score': 0, "
        "'severity': 'LOW'}, 'issues': []}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    src = tmp_path / "skill.md"
    src.write_text("# Skill\nDo the thing with proof.\n")
    report = tmp_path / "report.json"
    scan = plugin_loader.scan_skill(src, report, binary=fake)
    assert not scan.blocked, scan.reason
    assert scan.score == 0
    assert _json.loads(report.read_text())["risk_assessment"]["score"] == 0
    assert os.access(fake, os.X_OK)
