"""Tests for the Phase 2 skill system (no Ollama needed).

Covers: the loader (all 16 starter skills, bad files rejected), the
matcher (one skill per request, explicit override, fallback), structured
output parsing (valid JSON, embedded JSON, bad JSON falls back plainly),
the agent integration (skill tools restricted, structured returned,
skill audited), and the API endpoints.
"""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, skills
from ora_dot.config import Settings
from ora_dot.database import Database

EXPECTED_SKILLS = skills.STARTER_SKILLS


def test_loader_loads_all_starter_skills():
    registry = skills.load_skills()
    assert sorted(registry) == sorted(EXPECTED_SKILLS)
    # P0 behaviour change (was 16): casual-chat joined the starter
    # pack as the 17th skill, with ZERO tools — a greeting must not
    # offer the model any tool. Lane G adds email-assistant as the
    # 18th skill (Gmail tools), and the Nov 2026 truthfulness fix
    # adds human-talk as the 19th, also ZERO tools — open-ended human
    # conversation must not offer the model any tool either. The
    # multi-agent workflow joins as the 20th skill — it splits one
    # task across several agents, each working at senior level. The
    # Astryx UI skill joins as the 21st — it builds frontend UI with
    # Meta's Astryx design system via its CLI (React 19+ gate).
    # Phase 4 (connected apps) adds calendar-assistant as the 22nd
    # skill (Google Calendar tools), right after email-assistant.
    # PROOFCHAIN v2 joined as the 23rd (this count was stale at 22),
    # and vision-assistant joins as the 24th (2026-12-16: attached
    # photo/screenshot -> vision_read_image OCR tool).
    # Every other skill still has tools.
    assert len(registry) == 24
    for name in EXPECTED_SKILLS:
        skill = registry[name]
        assert skill.description.strip()
        assert skill.system_prompt.strip()
        if name in ("casual-chat", "human-talk"):
            assert skill.tools == [], name
        else:
            assert skill.tools, name
        assert set(skill.tools) <= skills.KNOWN_TOOLS
        assert skill.output_fields, name
        field_names = [f.name for f in skill.output_fields]
        assert len(field_names) == len(set(field_names)), name
        assert all(f.type in skills.FIELD_TYPES for f in skill.output_fields)


def test_loader_rejects_bad_skill_files(tmp_path):
    def _write(name, data):
        d = tmp_path / name
        d.write_text(json.dumps(data) if not isinstance(data, str) else data)
        return tmp_path

    good = {
        "name": "general-assistant",
        "description": "ok",
        "keywords": [],
        "tools": ["read_file"],
        "system_prompt": "do it",
        "output_fields": [{"name": "answer", "type": "string", "description": "x"}],
    }

    # Unknown tool.
    bad = dict(good, tools=["fly_to_moon"])
    with pytest.raises(skills.SkillError, match="unknown tool"):
        skills.load_skills(_write("general-assistant.json", bad))

    # Missing output fields.
    bad = dict(good)
    del bad["output_fields"]
    with pytest.raises(skills.SkillError, match="output_fields"):
        skills.load_skills(_write("general-assistant.json", bad))

    # Bad field type.
    bad = dict(good, output_fields=[
        {"name": "answer", "type": "magic", "description": "x"}])
    with pytest.raises(skills.SkillError, match="type must be"):
        skills.load_skills(_write("general-assistant.json", bad))

    # Name must match the file name.
    bad = dict(good, name="something-else")
    with pytest.raises(skills.SkillError, match="must match file name"):
        skills.load_skills(_write("general-assistant.json", bad))

    # Not JSON at all.
    with pytest.raises(skills.SkillError, match="not valid JSON"):
        skills.load_skills(_write("general-assistant.json", "{nope"))

    # Empty directory.
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(skills.SkillError, match="no skills found"):
        skills.load_skills(empty)


def test_matcher_routes_by_keywords():
    registry = skills.load_skills()
    cases = [
        ("explain this code to me", "code-explain"),
        ("write a function that adds two numbers", "code-write"),
        ("this code is broken, it crashes on line 4", "code-fix"),
        ("review my code and tell me what is wrong", "code-review"),
        ("write a test for the login function", "test-author"),
        ("summarize this document for me", "document-summarize"),
        ("draft a letter to my landlord", "document-draft"),
        ("compare these two documents", "document-compare"),
        ("research the latest news about electric cars", "research-public-web"),
        ("make a plan for this project", "workspace-plan"),
        ("organize my notes", "notes-organize"),
        ("organize the files in my downloads folder", "files-organize"),
        ("analyze this csv file and give me totals", "spreadsheet-analyze"),
        ("remind me every day at 9am to call mom", "schedule-task"),
        ("split this work across multiple agents", "multi-agent-workflow"),
    ]
    for message, expected in cases:
        assert skills.match_skill(message, registry).name == expected, message


def test_matcher_fallback_and_explicit_override():
    registry = skills.load_skills()
    # P0 behaviour change: a plain greeting now routes to casual-chat
    # (0 tools), not general-assistant. An empty message still falls
    # back to general-assistant — there is nothing to match on.
    assert skills.match_skill("hello there", registry).name == "casual-chat"
    assert skills.match_skill("hi dot", registry).name == "casual-chat"
    assert skills.match_skill("", registry).name == "general-assistant"
    # Explicit skill wins over keywords.
    s = skills.match_skill("explain this code", registry, explicit="code-write")
    assert s.name == "code-write"
    # Unknown explicit name falls back to matching, not a crash.
    s = skills.match_skill("explain this code", registry, explicit="no-such-skill")
    assert s.name == "code-explain"


def test_multi_agent_workflow_skill_loads_and_routes():
    """The multi-agent build workflow skill (20th starter skill):
    discoverable through the real loader, routable by keywords,
    selectable explicitly, and carrying the full workflow prompt."""
    registry = skills.load_skills()
    skill = registry["multi-agent-workflow"]
    assert skill.name == "multi-agent-workflow"
    assert skill.description.strip()
    assert skill.system_prompt.strip()
    # The workflow content actually landed — senior bar + hard rules.
    prompt = skill.system_prompt
    assert "senior" in prompt.lower()
    assert "TDD" in prompt
    assert "Controller" in prompt
    assert skill.tools, "multi-agent-workflow"
    assert set(skill.tools) <= skills.KNOWN_TOOLS
    assert skill.output_fields, "multi-agent-workflow"
    field_names = [f.name for f in skill.output_fields]
    assert len(field_names) == len(set(field_names))
    # Keyword routing: a split-across-agents request picks this skill.
    assert (skills.match_skill("split this work across multiple agents", registry).name
            == "multi-agent-workflow")
    # Explicit selection wins even when keywords do not match.
    assert (skills.match_skill("hello", registry, explicit="multi-agent-workflow").name
            == "multi-agent-workflow")


def test_parse_structured():
    registry = skills.load_skills()
    skill = registry["code-explain"]

    good = json.dumps({
        "summary": "It adds two numbers.",
        "key_points": ["uses a loop"],
        "files_read": ["a.py"],
    })
    assert skills.parse_structured(good, skill) == {
        "summary": "It adds two numbers.",
        "key_points": ["uses a loop"],
        "files_read": ["a.py"],
    }

    # JSON embedded in prose is extracted.
    assert skills.parse_structured(f"Here it is:\n{good}\nHope that helps.", skill) == {
        "summary": "It adds two numbers.",
        "key_points": ["uses a loop"],
        "files_read": ["a.py"],
    }

    # Extra fields are dropped, not an error.
    extra = json.dumps({
        "summary": "s", "key_points": [], "files_read": [], "surprise": 1,
    })
    assert skills.parse_structured(extra, skill) == {
        "summary": "s", "key_points": [], "files_read": [],
    }

    # Missing field, wrong type, not JSON, empty — all fall back to None.
    assert skills.parse_structured(
        json.dumps({"summary": "s", "key_points": []}), skill) is None
    assert skills.parse_structured(
        json.dumps({"summary": "s", "key_points": "not a list",
                    "files_read": []}), skill) is None
    assert skills.parse_structured("just plain words", skill) is None
    assert skills.parse_structured("", skill) is None
    assert skills.parse_structured('{"summary": "unclosed', skill) is None


class _JsonAdapter:
    """Fake model that returns one JSON reply, after checking the tools
    it was offered are exactly the skill's tools."""

    def __init__(self, reply_json: dict, expected_tools: set[str]):
        self.reply_json = reply_json
        self.expected_tools = expected_tools
        self.seen_tools: set[str] | None = None

    def chat(self, messages, tools=None, model=None):
        self.seen_tools = {t["function"]["name"] for t in (tools or [])}
        assert self.seen_tools == self.expected_tools, self.seen_tools
        return {"role": "assistant", "content": json.dumps(self.reply_json)}


def test_agent_uses_skill_restricts_tools_returns_structured(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    registry = skills.load_skills()
    adapter = _JsonAdapter(
        {"summary": "It prints hello.", "key_points": [], "files_read": ["x.py"]},
        expected_tools={"read_file", "list_dir"},
    )
    result = agent.run_chat(
        db, settings, adapter, "explain this code", skill_registry=registry)
    assert result["skill"] == "code-explain"
    # Nov 2026 truthfulness fix: the claim guardrail verifies
    # structured file fields against this turn's tool results. The
    # fake model claimed files_read ["x.py"] but called no tool, so
    # the unverified entry is dropped — the summary and key_points
    # (prose, not action claims) still parse through unchanged.
    assert result["structured"] == {
        "summary": "It prints hello.", "key_points": [], "files_read": []}
    assert adapter.seen_tools == {"read_file", "list_dir"}
    kinds = [(e["kind"], e["action"]) for e in audit.list_events(db, limit=10)]
    assert ("skill", "code-explain") in kinds


def test_agent_plain_text_reply_still_works(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    registry = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "Hello in plain words."}

    result = agent.run_chat(
        db, settings, PlainAdapter(), "summarize this document",
        skill_registry=registry)
    assert result["skill"] == "document-summarize"
    assert result["structured"] is None
    assert result["reply"] == "Hello in plain words."


def test_agent_explicit_skill_wins(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    registry = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    result = agent.run_chat(
        db, settings, PlainAdapter(), "explain this code",
        skill_name="code-fix", skill_registry=registry)
    assert result["skill"] == "code-fix"


def test_api_skills_endpoints(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": json.dumps({
                "summary": "s", "key_points": [], "files_read": []})}

    app.state.adapter = PlainAdapter()
    client = TestClient(app)

    r = client.get("/api/skills")
    assert r.status_code == 200
    names = [s["name"] for s in r.json()["skills"]]
    assert names == EXPECTED_SKILLS

    r = client.get("/api/skills/code-fix")
    assert r.status_code == 200
    assert r.json()["name"] == "code-fix"
    # SPEC CHANGE (Phase 8, Shell v2): code-fix now has the shell so
    # it can run the tests that prove its fix. The gate (card for
    # anything that changes things, hard card for dangerous) is what
    # keeps it safe, not the skill list.
    assert set(r.json()["tools"]) == {"read_file", "write_file",
                                      "list_dir", "shell"}

    r = client.get("/api/skills/no-such-skill")
    assert r.json()["error"].startswith("unknown skill")

    # P1: POST /api/chat starts a run (202) — the reply arrives by
    # polling the run, it is no longer returned synchronously.
    r = client.post("/api/chat", json={
        "message": "explain this code", "skill": "code-explain"})
    assert r.status_code == 202
    started = r.json()
    assert started["status"] in ("queued", "running")
    assert started["run_id"].startswith("run-")
    assert started["stage_label"] in ("Queued", "Reading documents", "Generating", "Done")
    body = None
    for _ in range(50):
        r = client.get(f"/api/chat/runs/{started['run_id']}")
        assert r.status_code == 200
        run = r.json()
        if run["status"] == "done":
            body = run["result"]
            break
        assert run["status"] in ("queued", "running")
        time.sleep(0.1)
    assert body is not None, "run did not finish"
    assert body["skill"] == "code-explain"
    assert body["structured"] == {
        "summary": "s", "key_points": [], "files_read": []}


def test_web_search_is_a_known_tool_for_live_questions():
    registry = skills.load_skills()
    assert "web_search" in registry["general-assistant"].tools
    assert "web_search" in registry["research-public-web"].tools
    # A plain live question still routes to general-assistant — and
    # that skill can now search instead of refusing.
    assert (skills.match_skill("hows the weather outside", registry).name
            == "general-assistant")
