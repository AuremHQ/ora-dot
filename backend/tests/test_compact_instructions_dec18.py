"""Compact instructions (Teji 2026-12-18): master ek jagah,
multi-agent chhota, PROJECT.md dobara garbage nahi banta."""

import json
from pathlib import Path

from ora_dot import house_rules
from ora_dot.project_memory import ProjectMemory

ROOT = Path(__file__).resolve().parents[2]


def test_master_prompt_ek_jagah_sab_rules():
    m = house_rules.MASTER_PROMPT
    assert "Qwen4-35B-A3B-abliterated" in m
    assert "qwen3:8b" not in m
    for needle in ("CODE EXISTS", "WIRED", "PROVEN", "COLOURS",
                   "DOWNLOAD", "Mission checklist", "Atka task resume",
                   "Cancel par rukna", "Galat folder",
                   "Har message hijack", "Save karun?"):
        assert needle in m, needle
    assert house_rules.HOUSE_RULES == m
    assert house_rules.CORE_RULES == ""


def test_multi_agent_skill_compact():
    data = json.loads(
        (ROOT / "backend/ora_dot/skills/multi-agent-workflow.json")
        .read_text(encoding="utf-8"))
    prompt = data["system_prompt"]
    assert len(prompt) < 9000
    assert "npm run build" in prompt
    assert "yarn build" not in prompt
    assert "EXPERIMENTAL" in prompt


def test_project_md_garbage_dobara_nahi(tmp_path):
    for i in range(300):
        (tmp_path / f"junk-{i}.log").write_text("x")
    (tmp_path / "backend").mkdir()
    (tmp_path / "package.json").write_text('{"scripts":{}}')
    pm = ProjectMemory(tmp_path)
    pm.dot.mkdir(parents=True)
    pm.project_md.write_text("# purana\n" + "kachra\n" * 3000,
                             encoding="utf-8")
    pm.ensure_project_md()
    text = pm.project_md.read_text(encoding="utf-8")
    assert len(text.encode()) < 8000
    assert "junk-0.log" not in text
    assert "- backend/" in text
