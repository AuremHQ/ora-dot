"""Tests for the Astryx UI skill (21st starter skill).

Covers: the loader (real loader parses astryx-ui.json, name == file
stem, tools ⊆ KNOWN_TOOLS incl. the gated shell), discovery (registry
+ /api/skills list + /api/skills/astryx-ui), keyword routing ("Build a
settings page with Astryx" routes here, not to general-assistant),
explicit selection, the skill content (all 9 hard rules, React 19
gate, CLI-only / no MCP route, 7 themes), and the agent integration
(fake model: exactly the skill's tools offered, structured output
returned).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, skills
from ora_dot.config import Settings
from ora_dot.database import Database


def test_astryx_ui_skill_loads():
    """The Astryx UI skill (21st starter skill): discoverable through
    the real loader, with the four tools it declares."""
    registry = skills.load_skills()
    assert "astryx-ui" in registry
    assert "astryx-ui" in skills.STARTER_SKILLS
    skill = registry["astryx-ui"]
    assert skill.name == "astryx-ui"
    assert skill.description.strip()
    assert skill.system_prompt.strip()
    assert set(skill.tools) == {"read_file", "write_file", "list_dir", "shell"}
    assert set(skill.tools) <= skills.KNOWN_TOOLS
    assert skill.output_fields, "astryx-ui"
    field_names = [f.name for f in skill.output_fields]
    assert len(field_names) == len(set(field_names))
    assert all(f.type in skills.FIELD_TYPES for f in skill.output_fields)
    assert [f.name for f in skill.output_fields] == [
        "summary", "components_used", "files_written", "notes",
    ]


def test_astryx_ui_skill_routes_by_keyword():
    """A settings-page request naming Astryx picks this skill — and a
    plain settings-page request without Astryx does not."""
    registry = skills.load_skills()
    assert (
        skills.match_skill("Build a settings page with Astryx", registry).name
        == "astryx-ui"
    )
    assert (
        skills.match_skill(
            "Build a settings page with Meta's design system", registry
        ).name
        == "astryx-ui"
    )
    # No Astryx in the request: must not over-match.
    assert (
        skills.match_skill("Build a settings page", registry).name
        != "astryx-ui"
    )
    # Explicit selection wins even when keywords do not match.
    assert (
        skills.match_skill("hello", registry, explicit="astryx-ui").name
        == "astryx-ui"
    )


def test_astryx_ui_skill_content_hard_rules():
    """The skill prompt carries all 9 hard rules, the React 19 gate,
    the CLI-only route (no MCP), and the 7 shipped themes."""
    registry = skills.load_skills()
    prompt = registry["astryx-ui"].system_prompt
    # 1. Look up docs/props BEFORE writing any UI code.
    assert "BEFORE writing any UI code" in prompt
    assert 'astryx build' in prompt
    assert 'astryx component' in prompt
    # 2. React 19+ gate — refuse on <19 AND on unknown/missing version.
    assert "React 19" in prompt
    assert "below 19" in prompt
    assert "cannot confirm React 19" in prompt
    assert "React 18" in prompt
    assert "read_file" in prompt and "package.json" in prompt
    # 3. Start every page from a template.
    assert "template" in prompt.lower()
    assert "No raw `<div>` page shells" in prompt
    # 4. Scoped package name always; unscoped astryx is forbidden.
    assert "npx @astryxdesign/cli" in prompt
    assert "never `npx astryx`" in prompt
    # 5. Themes via the CLI — only the 7 shipped themes exist.
    for theme in ("neutral", "butter", "chocolate", "matcha", "stone",
                  "gothic", "y2k"):
        assert theme in prompt
    assert "Only the 7 shipped themes exist" in prompt
    # 6. Templates for scaffolding.
    assert "astryx template --list" in prompt
    # 7. Run init once, before writing UI.
    assert "npx @astryxdesign/cli init" in prompt
    # 8. Typed JSON for machine reads.
    assert "--json" in prompt
    # 9. Beta discipline — pin the exact CLI version.
    assert "pin the exact CLI version" in prompt
    assert "150+" in prompt
    # Gotcha: "Asterisk" is the wrong name.
    assert "Asterisk" in prompt
    # CLI-only: no MCP route anywhere in the skill. (The prompt does
    # name MCP only to forbid it: "Never use MCP for Astryx".)
    assert "atmeta.com/mcp" not in prompt
    assert "Never use MCP for Astryx" in prompt
    assert "There is NO MCP route" in prompt
    # The worked example is real (from the CLI): Button import + props.
    assert "import {Button} from '@astryxdesign/core/Button'" in prompt
    assert "'primary'|'secondary'|'ghost'|'destructive'" in prompt


def test_astryx_ui_skill_api_endpoints(tmp_path):
    """Discovery through the real API layer: /api/skills lists
    astryx-ui in STARTER_SKILLS order, and /api/skills/astryx-ui
    returns it with exactly its four tools."""
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    client = TestClient(app)

    r = client.get("/api/skills")
    assert r.status_code == 200
    names = [s["name"] for s in r.json()["skills"]]
    assert names == skills.STARTER_SKILLS
    assert "astryx-ui" in names

    r = client.get("/api/skills/astryx-ui")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "astryx-ui"
    assert set(body["tools"]) == {"read_file", "write_file", "list_dir", "shell"}
    # The gated shell is offered: shell sits in MUTATING_TOOLS, so
    # every CLI command still opens one approval card for the user.
    assert "shell" in body["tools"]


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


def test_agent_astryx_request_offers_skill_tools_returns_structured(tmp_path):
    """An Astryx request offers exactly the skill's tools (incl. the
    gated shell) and returns structured output."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    registry = skills.load_skills()
    adapter = _JsonAdapter(
        {"summary": "Built a settings page from the Astryx template.",
         "components_used": ["Button"],
         "files_written": [], "notes": []},
        expected_tools={"read_file", "write_file", "list_dir", "shell"},
    )
    result = agent.run_chat(
        db, settings, adapter, "Build a settings page with Astryx",
        skill_registry=registry)
    assert result["skill"] == "astryx-ui"
    assert result["structured"] == {
        "summary": "Built a settings page from the Astryx template.",
        "components_used": ["Button"],
        "files_written": [], "notes": []}
    assert adapter.seen_tools == {"read_file", "write_file", "list_dir", "shell"}
