"""GitHub repo SCAN tool — tree / file read / code search (read-only).

Dec 16 gap: Dot told Teji it has no tool to scan repo files and
would need shell/clone, and could not answer "tumha apna github org
ke access kaisa du?". Existing tools only listed org repos and read
one repo's visibility, both token-only. This file pins the missing
link: ``github_scan_repo`` (action tree|file|search) over the GitHub
API — public repos scan with NO token, private/search needs the
vault/env token, and every no-access answer carries the plain steps
to give Dot org access. Transport stubbed; no real token/network.
"""

import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, agent_double_lock, audit, github, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool

STUB_TOKEN = "stub-scan-token-not-real"
ORG = "AuremHQ"


class _StubTransport:
    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []
        self.headers_seen = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url))
        self.headers_seen.append(dict(headers or {}))
        return self.routes.get(
            (method, url), (404, {"message": "Not Found"}))


@pytest.fixture
def stub_github():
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


TREE_URL = f"https://api.github.com/repos/{ORG}/Aurem/contents"
TREE_ENTRIES = [
    {"name": "README.md", "path": "README.md", "type": "file",
     "size": 120, "html_url": f"https://github.com/{ORG}/Aurem/blob/main/README.md",
     "download_url": "https://raw.example/README.md", "sha": "abc"},
    {"name": "backend", "path": "backend", "type": "dir", "size": 0,
     "html_url": f"https://github.com/{ORG}/Aurem/tree/main/backend",
     "download_url": None, "sha": "def"},
]


# --- (1) public repo scans with NO token -------------------------------

def test_public_tree_scan_without_token(tmp_path, stub_github):
    stub_github.routes[("GET", TREE_URL)] = (200, TREE_ENTRIES)
    db, settings = _setup(tmp_path)  # no token anywhere
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "tree"})
    assert r["ok"] is True, r
    assert [e["path"] for e in r["entries"]] == ["README.md", "backend"]
    assert r["entries"][0]["type"] == "file"
    assert r["authenticated"] is False
    # Anonymous: no Authorization header was sent at all.
    assert "Authorization" not in stub_github.headers_seen[0]


def test_public_file_read_without_token(tmp_path, stub_github):
    body = "# Aurem\nhello scan\n"
    url = f"https://api.github.com/repos/{ORG}/Aurem/contents/README.md"
    stub_github.routes[("GET", url)] = (200, {
        "name": "README.md", "path": "README.md", "type": "file",
        "size": len(body), "encoding": "base64",
        "content": base64.b64encode(body.encode()).decode(),
        "html_url": f"https://github.com/{ORG}/Aurem/blob/main/README.md"})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "file", "path": "README.md"})
    assert r["ok"] is True, r
    assert "hello scan" in r["content"]
    assert r["authenticated"] is False


def test_repo_arg_accepts_owner_slash_repo_and_url(tmp_path, stub_github):
    stub_github.routes[("GET", TREE_URL)] = (200, TREE_ENTRIES)
    db, settings = _setup(tmp_path)
    for repo in ("AuremHQ/Aurem", "https://github.com/AuremHQ/Aurem",
                 "https://github.com/AuremHQ/Aurem.git"):
        r = run_tool(db, settings, "github_scan_repo",
                     {"repo": repo, "action": "tree"})
        assert r["ok"] is True, (repo, r)
        assert r["repo"] == "AuremHQ/Aurem"


# --- (2) token path: private repo + search -----------------------------

def test_private_tree_scan_with_token_sends_bearer(tmp_path, stub_github):
    url = f"https://api.github.com/repos/{ORG}/ora-dot/contents/backend"
    stub_github.routes[("GET", url)] = (200, TREE_ENTRIES)
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "ora-dot", "action": "tree", "path": "backend"})
    assert r["ok"] is True, r
    assert r["authenticated"] is True
    assert stub_github.headers_seen[0].get("Authorization") == (
        f"Bearer {STUB_TOKEN}")
    assert STUB_TOKEN not in json.dumps(r)
    for ev in audit.list_events(db):
        assert STUB_TOKEN not in (ev.get("detail") or "")
        assert STUB_TOKEN not in (ev.get("target") or "")


def test_code_search_with_token(tmp_path, stub_github):
    url = ("https://api.github.com/search/code?q="
           "github_scan_repo+repo%3AAuremHQ%2Fora-dot&per_page=20")
    stub_github.routes[("GET", url)] = (200, {
        "total_count": 1,
        "items": [{"name": "tools.py", "path": "backend/ora_dot/tools.py",
                   "html_url": "https://github.com/AuremHQ/ora-dot/blob/main/backend/ora_dot/tools.py",
                   "repository": {"full_name": "AuremHQ/ora-dot"},
                   "text_matches": [{"fragment": "github_scan_repo"}]}]})
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "ora-dot", "action": "search",
                  "query": "github_scan_repo"})
    assert r["ok"] is True, r
    assert r["matches"][0]["path"] == "backend/ora_dot/tools.py"
    assert "github_scan_repo" in r["matches"][0]["fragment"]


def test_search_without_token_says_how_to_give_access(tmp_path, stub_github):
    """Code search needs auth on GitHub's side: no token -> plain
    message + org-access steps, zero API calls, nothing invented."""
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "ora-dot", "action": "search", "query": "x"})
    assert r["ok"] is False
    assert r.get("not_connected") is True
    steps = " ".join(r.get("setup_steps") or [])
    assert "personal-access-tokens" in steps
    assert "AuremHQ" in steps
    assert "request_credential" in steps or "vault" in steps.lower()
    assert stub_github.calls == []


def test_private_repo_without_token_404_carries_steps(tmp_path, stub_github):
    """Anonymous 404 = public repo missing OR private repo hidden.
    The answer must say that plainly and carry the access steps."""
    url = f"https://api.github.com/repos/{ORG}/ora-dot/contents"
    stub_github.routes[("GET", url)] = (404, {"message": "Not Found"})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "ora-dot", "action": "tree"})
    assert r["ok"] is False
    assert "private" in r["error"].lower()
    assert r.get("setup_steps")
    assert "entries" not in r


def test_list_repos_not_connected_now_carries_steps(tmp_path):
    """The original user question — how to give org access — is
    answered by the existing list tool's not-connected result too."""
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is False
    assert "not connected" in r["error"].lower()
    steps = " ".join(r.get("setup_steps") or [])
    assert "personal-access-tokens" in steps
    assert "Contents" in steps


# --- (3) validation: nothing walks the API path ------------------------

def test_bad_args_rejected_without_api_call(tmp_path, stub_github):
    db, settings = _setup(tmp_path, token=STUB_TOKEN)
    bad = [
        {"repo": "../secret", "action": "tree"},
        {"repo": "a/b/c", "action": "tree"},
        {"repo": "", "action": "tree"},
        {"repo": "ora-dot", "action": "delete"},
        {"repo": "ora-dot", "action": "file", "path": "../etc/passwd"},
        {"repo": "ora-dot", "action": "file", "path": "/etc/passwd"},
        {"repo": "ora-dot", "action": "file"},
        {"repo": "ora-dot", "action": "search", "query": "  "},
        {"repo": "ora-dot", "action": "tree", "ref": "../main"},
    ]
    for args in bad:
        r = run_tool(db, settings, "github_scan_repo", args)
        assert r["ok"] is False, args
    assert stub_github.calls == []


def test_file_action_on_dir_and_tree_on_file_hint(tmp_path, stub_github):
    url = f"https://api.github.com/repos/{ORG}/Aurem/contents/backend"
    stub_github.routes[("GET", url)] = (200, TREE_ENTRIES)
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "file", "path": "backend"})
    assert r["ok"] is False
    assert "tree" in r["error"]


def test_binary_file_refused_plainly(tmp_path, stub_github):
    url = f"https://api.github.com/repos/{ORG}/Aurem/contents/logo.png"
    stub_github.routes[("GET", url)] = (200, {
        "name": "logo.png", "path": "logo.png", "type": "file",
        "size": 4, "encoding": "base64",
        "content": base64.b64encode(b"\x89PNG").decode()})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "file", "path": "logo.png"})
    assert r["ok"] is False
    assert "binary" in r["error"].lower() or "text" in r["error"].lower()


# --- (4) wiring: schema, skill, capability, member lock ----------------

def test_scan_tool_registered_and_read_only():
    names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert "github_scan_repo" in names
    assert "github_scan_repo" in skills.KNOWN_TOOLS
    assert "github_scan_repo" in skills.allowed_tools("general-assistant")
    from ora_dot import gates

    assert "github_scan_repo" not in gates.MUTATING_TOOLS
    assert "github_scan_repo" not in gates.NEVER_AUTO_RUN


def test_scan_tool_allowed_under_general_assistant(tmp_path, stub_github):
    stub_github.routes[("GET", TREE_URL)] = (200, TREE_ENTRIES)
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "tree"},
                 skill="general-assistant")
    assert r["ok"] is True, r
    r = run_tool(db, settings, "github_scan_repo",
                 {"repo": "Aurem", "action": "tree"}, skill="casual-chat")
    assert r["ok"] is False
    assert r.get("refused_by") == "skill-allowlist"


def test_member_never_sees_or_runs_github_tools(tmp_path):
    """G1: member allow-list stays web_search only, and Lock 2
    (ToolGate/visible_tools) treats github_* as owner-only — the
    scan tool (and the older github tools) never leak to a member."""
    member = agent_double_lock.UserContext("7", "user")
    owner = agent_double_lock.UserContext("1", "owner")
    all_tools = ["web_search", "github_scan_repo", "github_list_repos",
                 "github_get_repo", "github_set_repo_visibility"]
    assert agent_double_lock.filter_tools_for_ctx(member, all_tools) == [
        "web_search"]
    assert agent_double_lock.visible_tools(member, all_tools) == [
        "web_search"]
    assert agent_double_lock.visible_tools(owner, all_tools) == all_tools
    for tool in all_tools[1:]:
        assert agent_double_lock.tool_allowed_for_ctx(member, tool) is False
        decision = agent_double_lock.ToolGate(tmp_path).authorize(
            member, tool, {"repo": "ora-dot"})
        assert decision.allowed is False, tool


def test_connected_line_mentions_scan_and_public_without_token(tmp_path):
    db, settings = _setup(tmp_path)
    line = agent.connected_services_text(settings, db)
    github_part = line.split("GitHub:")[1].split("\n")[0].lower()
    assert "not connected" in github_part
    assert "scan" in github_part
    assert "public" in github_part
    settings.github_token = STUB_TOKEN
    line = agent.connected_services_text(settings, db)
    github_part = line.split("GitHub:")[1].split("\n")[0].lower()
    assert "scan" in github_part
    assert STUB_TOKEN not in line
