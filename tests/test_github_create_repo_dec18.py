"""Lane 4 (2026-12-18) — Dot naya GitHub repo bana sakta hai?

Pehle: NAHI. GitHub tools sirf list/get/scan/visibility the
(tools.py), client me create method nahi tha (github.py), aur
vault PAT ka documented scope Contents + Pull requests
read/write, sirf ora-dot (sentinel_github.WRITE_SETUP_STEPS) —
repo CREATE ke liye Repository creation (ya purana
Administration) read/write chahiye, jo us scope me NAHI hai.

Fix: github_create_repo tool, visibility tool ke exact pattern
par — vault PAT only, approval card lazmi (MUTATING_TOOLS +
NEVER_AUTO_RUN, koi autonomy mode card skip nahi karta),
scheduled run me held, org AuremHQ hardcoded, private default,
public sirf saaf bolne par. PAT permission ab bhi Teji ko deni
hai: 403 par result exact setup_steps deta hai, fail closed,
koi jhootha "ban gaya" nahi.

GitHub API transport edge par stubbed hai, PAT stubbed vault
login — asal repo kabhi create nahi hota, asal token/network
kabhi nahi.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, gates, github, skills, vault
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import SCHEDULE_HELD_TOOLS, TOOL_SCHEMAS, run_tool

VAULT_TOKEN = "ghp_stub_vault_token_create_repo"
ORG = "AuremHQ"
CREATE_URL = f"https://api.github.com/orgs/{ORG}/repos"


def _repo(name, private):
    return {
        "name": name,
        "full_name": f"{ORG}/{name}",
        "private": private,
        "visibility": "private" if private else "public",
        "html_url": f"https://github.com/{ORG}/{name}",
        "default_branch": "main",
    }


class _StubTransport:
    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []
        self.last_headers = {}

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, payload))
        self.last_headers = dict(headers or {})
        return self.routes.get(
            (method, url), (404, {"message": "Not Found"}))

    def post_calls(self):
        return [c for c in self.calls if c[0] == "POST"]


@pytest.fixture
def stub_github():
    transport = _StubTransport({})
    github.set_fake_transport(transport)
    yield transport
    github.clear_fake_transport()


def _setup(tmp_path, vault_token=VAULT_TOKEN, env_token=None):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    if vault_token is not None:
        r = vault.create_login(db, tmp_path, "github.com", "TjSandhu",
                               vault_token)
        assert r["ok"] is True
    if env_token is not None:
        settings.github_token = env_token
    return db, settings


def _created_routes(name="legacy-convert", private=True):
    return {("POST", CREATE_URL): (201, _repo(name, private))}


# --- happy path: private default, org locked, vault token -------------

def test_create_repo_private_by_default(tmp_path, stub_github):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"})
    assert r["ok"] is True
    assert r["repository"]["full_name"] == "AuremHQ/legacy-convert"
    assert r["repository"]["visibility"] == "private"
    posts = stub_github.post_calls()
    assert len(posts) == 1
    assert posts[0][1] == CREATE_URL
    assert posts[0][2]["name"] == "legacy-convert"
    assert posts[0][2]["private"] is True
    assert stub_github.last_headers.get("Authorization") == (
        f"Bearer {VAULT_TOKEN}")
    assert VAULT_TOKEN not in json.dumps(r)


def test_create_repo_public_only_when_explicit(tmp_path, stub_github):
    stub_github.routes.update(_created_routes(private=False))
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert", "visibility": "public",
                  "description": "Legacy convert project"})
    assert r["ok"] is True
    assert r["repository"]["visibility"] == "public"
    payload = stub_github.post_calls()[0][2]
    assert payload["private"] is False
    assert payload["description"] == "Legacy convert project"


def test_create_repo_bad_visibility_refused_pre_request(
        tmp_path, stub_github):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert", "visibility": "internal"})
    assert r["ok"] is False
    assert stub_github.calls == []


@pytest.mark.parametrize("bad", ["../evil", "a/b", ".", "..", "",
                                 "has space", "semi;colon"])
def test_create_repo_bad_name_refused_pre_request(
        tmp_path, stub_github, bad):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo", {"repo": bad})
    assert r["ok"] is False
    assert stub_github.calls == []


# --- PAT links: vault only, 403 = exact missing permission ------------

def test_create_repo_env_token_alone_never_runs(tmp_path, stub_github):
    """Visibility tool wala rule: env token write ka saboot nahi,
    sirf vault PAT. Env-only = not connected, zero API calls."""
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path, vault_token=None,
                          env_token="ghp_stub_env_token")
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"})
    assert r["ok"] is False
    assert r.get("not_connected") is True
    assert stub_github.calls == []


def test_create_repo_403_names_missing_pat_permission(
        tmp_path, stub_github):
    """Aaj ka asal PAT (Contents + Pull requests, sirf ora-dot)
    create par 403 dega. Result jhooth nahi bolega: exact
    missing permission + setup_steps, koi repository nahi."""
    stub_github.routes.update({
        ("POST", CREATE_URL): (403, {"message": "Resource not "
                                     "accessible by personal access "
                                     "token"})})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"})
    assert r["ok"] is False
    assert "repository" not in r
    steps = " ".join(r.get("setup_steps") or [])
    assert "Repository creation" in steps
    assert "AuremHQ" in steps
    assert VAULT_TOKEN not in json.dumps(r)


def test_create_repo_422_already_exists_plain(tmp_path, stub_github):
    stub_github.routes.update({
        ("POST", CREATE_URL): (422, {"message": "Repository creation "
                                     "failed.",
                                     "errors": [{"message": "name "
                                                 "already exists on "
                                                 "this account"}]})})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "ora-dot"})
    assert r["ok"] is False
    assert "already exists" in r["error"]
    assert "repository" not in r


# --- approval gate: card lazmi, kabhi auto nahi, schedule held --------

def test_chat_call_opens_card_and_makes_no_call(tmp_path, stub_github):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"},
                 gate=gates.Gate.chat(run_id="lane4-run-1"))
    assert r["ok"] is False
    assert "needs approval" in r["error"]
    assert r.get("approval_id")
    approval = r["approval"]
    assert approval["tool"] == "github_create_repo"
    assert "legacy-convert" in approval["what"]
    assert "private" in approval["what"]
    assert VAULT_TOKEN not in json.dumps(approval)
    assert stub_github.calls == []


def test_approved_card_creates_exactly_once(tmp_path, stub_github):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"},
                 gate=gates.Gate.chat(run_id="lane4-run-2"))
    out = gates.approve(
        db, settings, r["approval_id"], actor="user",
        executor=lambda t, a: run_tool(
            db, settings, t, a, gate=gates.Gate(origin="approved")))
    assert out["ok"] is True
    assert out["result"]["ok"] is True
    assert out["result"]["repository"]["visibility"] == "private"
    assert len(stub_github.post_calls()) == 1


def test_create_repo_never_auto_runs(tmp_path, stub_github):
    db, _settings = _setup(tmp_path)
    assert "github_create_repo" in gates.MUTATING_TOOLS
    assert "github_create_repo" in gates.NEVER_AUTO_RUN
    assert "github_create_repo" not in gates.GRANTABLE_TOOLS
    for mode in ("auto-review", "run-everything"):
        gates.set_autonomy_mode(db, mode)
        assert gates.auto_run_allowed(
            db, "github_create_repo",
            {"repo": "legacy-convert"}) is False


def test_schedule_run_holds_create_repo(tmp_path, stub_github):
    stub_github.routes.update(_created_routes())
    db, settings = _setup(tmp_path)
    assert "github_create_repo" in SCHEDULE_HELD_TOOLS
    r = run_tool(db, settings, "github_create_repo",
                 {"repo": "legacy-convert"},
                 gate=gates.Gate.schedule(task_id=41))
    assert r["ok"] is False
    assert "held_for_review" in r
    assert stub_github.calls == []


# --- wiring: schema, skill allowlist, capability line -----------------

def test_create_repo_wiring():
    names = [s["function"]["name"] for s in TOOL_SCHEMAS]
    assert "github_create_repo" in names
    assert "github_create_repo" in skills.KNOWN_TOOLS
    assert "github_create_repo" in skills.allowed_tools(
        "general-assistant")
    line = agent._TOOL_CAPABILITY_WORDS["github_create_repo"]
    assert "approval card" in line
    assert "private" in line
