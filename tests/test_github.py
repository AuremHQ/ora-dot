"""T5-read — GitHub READ tool: list org repos + get repo visibility.

Acceptance tests (TDD red first). The GitHub API is stubbed at the
transport edge — no real token, no real network call, ever. The
fixture repos are the verified real AuremHQ list (Dec 1, via the
GitHub API): 4 public (Aurem, weight-space-programming,
business-phone, ora-grounding) + private ones (ora-dot, kuchu-puchu,
aurem-deployer, aurem-loop, secure-team-workspace). They are fixtures
only — the tool itself returns whatever the API returns, never a
hard-coded list, so a stubbed 5th repo must never appear and a real
5th repo must never be dropped.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, github, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool

STUB_TOKEN = "stub-test-token-abc123"
ORG = "AuremHQ"
LIST_URL = f"https://api.github.com/orgs/{ORG}/repos?per_page=100&type=all"


def _repo(name, private):
    return {
        "name": name,
        "full_name": f"{ORG}/{name}",
        "private": private,
        "visibility": "private" if private else "public",
        "html_url": f"https://github.com/{ORG}/{name}",
    }


# The verified real public list — fixtures only, never hard-coded
# into the tool.
PUBLIC_FIXTURES = [
    _repo("Aurem", False),
    _repo("weight-space-programming", False),
    _repo("business-phone", False),
    _repo("ora-grounding", False),
]


class _StubTransport:
    """A faithful stub of the GitHub transport edge: one request in,
    one (status, json) out. Records every call + the auth header, so
    tests can prove the token was sent as a Bearer header and never
    came back in a result."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []
        self.last_headers = {}

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url))
        self.last_headers = dict(headers or {})
        return self.routes.get(
            (method, url), (404, {"message": "Not Found"}))


@pytest.fixture
def stub_github():
    """Install a stub transport for one test, always clear it after —
    a leaked stub would hide a real-network bug in the next test."""
    transport = _StubTransport({})
    github.set_fake_transport(transport)
    yield transport
    github.clear_fake_transport()


def _setup(tmp_path, token=None):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    if token is not None:
        settings.github_token = token
    return db, settings


def _list_routes(repos=None):
    return {(("GET", LIST_URL)): (200, list(repos if repos is not None
                                            else PUBLIC_FIXTURES))}


# --- (1) list: exactly what the API returns, nothing invented ---------

def test_list_repos_returns_exactly_the_stubbed_four(tmp_path, stub_github):
    """Stubbed API returns 4 repos -> the tool returns exactly those
    4, names + visibility, via run_tool (the real dispatch path)."""
    stub_github.routes.update(_list_routes())
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is True
    repos = r["repositories"]
    assert [x["name"] for x in repos] == [
        "Aurem", "weight-space-programming", "business-phone",
        "ora-grounding"]
    assert [x["visibility"] for x in repos] == ["public"] * 4
    assert all(x["private"] is False for x in repos)
    # The token went out as a Bearer header, exactly once.
    assert stub_github.last_headers.get("Authorization") == (
        f"Bearer {STUB_TOKEN}")
    assert len(stub_github.calls) == 1


def test_list_repos_has_no_invented_fifth_repo(tmp_path, stub_github):
    """Gap 1: the Dec 1 turn invented a 5th repo (claude-ai-mcp).
    The tool returns the API list verbatim — no invented entry, ever."""
    stub_github.routes.update(_list_routes())
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is True
    names = [x["name"] for x in r["repositories"]]
    assert len(names) == 4
    assert "claude-ai-mcp" not in names
    assert "claude-ai-mcp" not in json.dumps(r)


def test_list_repos_returns_private_repos_too(tmp_path, stub_github):
    """The org list is public + private the token can see — a
    private repo in the stubbed answer comes back with private=True."""
    stubbed = PUBLIC_FIXTURES + [_repo("ora-dot", True)]
    stub_github.routes.update(_list_routes(stubbed))
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is True
    by_name = {x["name"]: x for x in r["repositories"]}
    assert len(by_name) == 5
    assert by_name["ora-dot"]["private"] is True
    assert by_name["ora-dot"]["visibility"] == "private"


# --- (2) get repo visibility -------------------------------------------

def test_get_repo_returns_private_visibility(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", f"https://api.github.com/repos/{ORG}/ora-dot"): (
            200, _repo("ora-dot", True))})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_get_repo",
                 {"repo": "ora-dot"})
    assert r["ok"] is True
    assert r["repository"]["name"] == "ora-dot"
    assert r["repository"]["visibility"] == "private"
    assert r["repository"]["private"] is True


def test_get_repo_returns_public_visibility(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", f"https://api.github.com/repos/{ORG}/Aurem"): (
            200, _repo("Aurem", False))})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_get_repo", {"repo": "Aurem"})
    assert r["ok"] is True
    assert r["repository"]["visibility"] == "public"
    assert r["repository"]["private"] is False


def test_get_repo_unknown_repo_fails_closed(tmp_path, stub_github):
    """A 404 from the API is a plain failure — never a guessed
    visibility, never an invented repo."""
    stub_github.routes.update({
        ("GET", f"https://api.github.com/repos/{ORG}/nope"): (
            404, {"message": "Not Found"})})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_get_repo", {"repo": "nope"})
    assert r["ok"] is False
    assert "repository" not in r


def test_get_repo_bad_name_rejected_without_api_call(tmp_path, stub_github):
    """A repo name is one path segment: '../x' or 'a/b' must be
    refused before any request — no path traversal into the API."""
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    for bad in ("", "../secret", "a/b", "ora-dot/../x"):
        r = run_tool(db, settings, "github_get_repo", {"repo": bad})
        assert r["ok"] is False, bad
    assert stub_github.calls == []


# --- (3) token missing -> plain "not connected", no crash ---------------

def test_token_missing_returns_not_connected(tmp_path):
    """No token configured: the tool says plainly it is not
    connected — no crash, no hallucinated repo data, no refusal
    sentence."""
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is False
    assert "not connected" in r["error"].lower()
    assert "repositories" not in r
    r2 = run_tool(db, settings, "github_get_repo", {"repo": "Aurem"})
    assert r2["ok"] is False
    assert "not connected" in r2["error"].lower()


def test_token_missing_client_never_touches_network(stub_github):
    """Client-level: with no token, list_repos returns before any
    transport call — the stub records zero calls."""
    settings = Settings(data_dir=Path("/tmp"), workdir=Path("/tmp"))
    client = github.GitHubClient(settings)
    r = client.list_repos()
    assert r["ok"] is False
    assert r.get("not_connected") is True
    assert stub_github.calls == []


# --- (4) token without access -> fail closed ----------------------------

def test_forbidden_token_fails_closed(tmp_path, stub_github):
    """Stubbed 403: the token cannot see the org — fail closed with
    a plain error, no partial list, no invented repos."""
    stub_github.routes.update({("GET", LIST_URL): (
        403, {"message": "Resource not accessible by integration"})})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is False
    assert "403" in r["error"]
    assert "repositories" not in r


def test_api_500_fails_closed(tmp_path, stub_github):
    stub_github.routes.update({("GET", LIST_URL): (
        500, {"message": "Server Error"})})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is False
    assert "repositories" not in r


# --- (5) token never leaks into results or the audit log ---------------

def test_token_never_in_result_or_audit(tmp_path, stub_github):
    stub_github.routes.update(_list_routes())
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is True
    assert STUB_TOKEN not in json.dumps(r)
    for ev in audit.list_events(db):
        assert STUB_TOKEN not in (ev.get("detail") or "")
        assert STUB_TOKEN not in (ev.get("target") or "")


# --- (6) wiring: schemas + KNOWN_TOOLS ---------------------------------

def test_github_tools_are_registered():
    """Both read tools exist in the schema list and in KNOWN_TOOLS,
    so a skill JSON may list them — and the WRITE tool exists too
    (T5-write): it is registered, in MUTATING_TOOLS (chat gate
    holds it for an approval card) and in NEVER_AUTO_RUN (no
    autonomy mode ever runs it without a card). The T5-read
    assertion that no write tool exists is superseded — the write
    tool is the point of T5-write."""
    names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert "github_list_repos" in names
    assert "github_get_repo" in names
    assert "github_set_repo_visibility" in names
    assert "github_list_repos" in skills.KNOWN_TOOLS
    assert "github_get_repo" in skills.KNOWN_TOOLS
    assert "github_set_repo_visibility" in skills.KNOWN_TOOLS
    from ora_dot import gates

    assert "github_set_repo_visibility" in gates.MUTATING_TOOLS
    assert "github_set_repo_visibility" in gates.NEVER_AUTO_RUN


def test_github_tools_allowed_under_general_assistant_skill(
        tmp_path, stub_github):
    """Wiring state (controller amendment, Dec 1 ~11:30): the tools ARE
    listed in general-assistant.json now, so the model path IS live —
    a call under general-assistant reaches the stubbed API. A skill
    with no GitHub tools (casual-chat) still refuses by allowlist,
    and the stub records no second call."""
    stub_github.routes.update(_list_routes())
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_list_repos", {},
                 skill="general-assistant")
    assert r["ok"] is True
    assert len(stub_github.calls) == 1
    r = run_tool(db, settings, "github_list_repos", {},
                 skill="casual-chat")
    assert r["ok"] is False
    assert r.get("refused_by") == "skill-allowlist"
    assert len(stub_github.calls) == 1


# --- (7) connected-services line flips with the token ------------------

def test_connected_services_line_flips_with_token(tmp_path):
    """T1 reviewer Finding 3: the hardcoded 'GitHub: not connected'
    line is tool-state-driven — it flips to connected when a token
    is present, and stays not connected when none is configured."""
    db, settings = _setup(tmp_path)
    assert "GitHub: not connected" in agent.connected_services_text(
        settings, db)
    settings.github_token = STUB_TOKEN
    line = agent.connected_services_text(settings, db)
    assert "GitHub: connected" in line
    assert "not connected" not in line.split("GitHub:")[1].split("\n")[0]
    assert STUB_TOKEN not in line
    settings.github_token = ""
    assert "GitHub: not connected" in agent.connected_services_text(
        settings, db)


class _SilentAdapter:
    """One plain reply, records the messages (system prompt included)."""

    def __init__(self, reply="noted"):
        self.reply = reply
        self.messages = None

    def chat(self, messages, tools=None, model=None):
        self.messages = messages
        return {"role": "assistant", "content": self.reply}


def _system_prompt_of(adapter):
    return "\n".join(
        m.get("content", "") for m in (adapter.messages or [])
        if m.get("role") == "system")


def test_connected_services_line_in_turn_prompt_flips(tmp_path):
    """Agent-level: a real turn's system prompt carries the flipped
    line when a token is configured, and the old line when not."""
    db, settings = _setup(tmp_path)
    adapter = _SilentAdapter()
    agent.run_chat(db, settings, adapter, "hi there",
                   skill_name="general-assistant")
    assert "GitHub: not connected" in _system_prompt_of(adapter)
    settings.github_token = STUB_TOKEN
    adapter2 = _SilentAdapter()
    agent.run_chat(db, settings, adapter2, "hi there",
                   skill_name="general-assistant")
    system = _system_prompt_of(adapter2)
    assert "GitHub: connected" in system
    assert STUB_TOKEN not in system


# --- (8) Gmail parenthetical scoped to the active skill's tools --------

def test_gmail_line_scoped_to_skill_tools(tmp_path):
    """T1 reviewer Finding 2: the Gmail '(read, search, draft,
    send)' parenthetical is scoped to the active skill's tools —
    full for email-assistant, dropped for a skill with no gmail_*
    tools. With no skill given, the legacy service-level wording
    is kept so existing callers do not change."""
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    email_line = agent.connected_services_text(
        settings, db, registry["email-assistant"])
    assert "Gmail: not connected" in email_line
    assert "(read, search, draft, send)" in email_line
    general_line = agent.connected_services_text(
        settings, db, registry["general-assistant"])
    assert "Gmail: not connected" in general_line
    # No tools parenthetical: "(not set up yet)" is connection
    # state, not a tools list — the tools words must be absent.
    assert "(read, search, draft, send)" not in general_line
    gmail_first_line = next(ln for ln in general_line.splitlines()
                            if "Gmail:" in ln)
    assert "read" not in gmail_first_line
    assert "draft" not in gmail_first_line
    assert "send" not in gmail_first_line
    legacy_line = agent.connected_services_text(settings, db)
    assert "(read, search, draft, send)" in legacy_line