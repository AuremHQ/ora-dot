"""A0 — GitHub Scope Auditor: T4 abuse tests for the write tool.

Scope answer under audit (see github.py): the client can reach
EXACTLY ONE org — AuremHQ, hardcoded — and any repo name under it
that the PAT can access. There is no code-level allowlist: the
PAT's scope is the only boundary, and the PAT does not exist yet.
These tests pin the abuse cases:

(A) schedule bypass — a scheduled run must NEVER execute a
    visibility change: it is held for review in the run's draft
    (the approval card is Teji's standing rule, no standing grant,
    ever). Before the fix the scheduled call ran the handler
    directly (SCHEDULE_HELD_TOOLS did not contain the tool).
(B) repo allowlist — only repos Teji names in
    GITHUB_VISIBILITY_REPOS may change visibility; everything else
    is refused pre-request with zero API calls. Default: empty
    (fail closed — no write until Teji names repos).
(C) "." / ".." as repo names — refused pre-request, like every
    other non-segment name (the regex alone accepts them).
(D) connected-services line — truthful about the write capability
    and driven by BOTH tokens (env read token + vault PAT), not
    just the env token.
(E) org lock — no call can escape AuremHQ, whatever name is passed.
(F) no client-side throttle exists today (documents the gap).

The GitHub API is stubbed at the transport edge and the PAT is a
stubbed vault login — no real token, no real network call, ever.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, gates, github, vault
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import SCHEDULE_HELD_TOOLS, run_tool

VAULT_TOKEN = "stub-vault-pat-xyz789"
ORG = "AuremHQ"
REPO_URL = f"https://api.github.com/repos/{ORG}/ora-dot"
DEPLOYER_URL = f"https://api.github.com/repos/{ORG}/aurem-deployer"


def _repo(name, private):
    return {
        "name": name,
        "full_name": f"{ORG}/{name}",
        "private": private,
        "visibility": "private" if private else "public",
        "html_url": f"https://github.com/{ORG}/{name}",
    }


class _StubTransport:
    """Stub of the GitHub transport edge: one request in, one
    (status, json) out. Records every call, so tests can prove a
    refused call made zero requests."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []
        self.last_headers = {}

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, payload))
        self.last_headers = dict(headers or {})
        return self.routes.get(
            (method, url), (404, {"message": "Not Found"}))

    def patch_calls(self):
        return [c for c in self.calls if c[0] == "PATCH"]


@pytest.fixture
def stub_github():
    """Install a stub transport for one test, always clear it after."""
    transport = _StubTransport({})
    github.set_fake_transport(transport)
    yield transport
    github.clear_fake_transport()


def _setup(tmp_path, vault_token=None, env_token=None, allow_repos=None):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    if vault_token is not None:
        r = vault.create_login(db, tmp_path, "github.com", "TjSandhu",
                               vault_token)
        assert r["ok"] is True
    if env_token is not None:
        settings.github_token = env_token
    if allow_repos is not None:
        # Plain assignment: the field exists after the fix; before
        # the fix this attribute is simply never read by the client,
        # so the allowlist tests fail by behaviour, not by error.
        settings.github_visibility_repos = frozenset(allow_repos)
    return db, settings


def _success_routes():
    return {
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    }


# --- (A) schedule bypass: held for review, never executed -------------

def test_schedule_run_cannot_change_visibility(tmp_path, stub_github):
    """A scheduled run calling the write tool must NOT execute it:
    the run holds the action for review in its draft, makes zero
    API calls, and creates no approval row. Before the fix the
    scheduled call fell through to direct execution and PATCHed."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.schedule(task_id=7))
    assert r["ok"] is False
    assert "held_for_review" in r
    assert r["held_for_review"]["tool"] == "github_set_repo_visibility"
    assert r["held_for_review"]["args"] == {
        "repo": "ora-dot", "visibility": "public"}
    assert "ora-dot" in r["held_for_review"]["what"]
    assert "public" in r["held_for_review"]["what"]
    assert stub_github.calls == []
    assert stub_github.patch_calls() == []


def test_schedule_hold_runs_before_skill_allowlist(tmp_path, stub_github):
    """The held check runs FIRST — a scheduled write under a narrow
    skill (casual-chat has no GitHub tools) is still held for
    review, not refused by the allowlist: the draft must hold the
    action for Teji to review, whatever skill routed the run."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.schedule(task_id=8),
                 skill="casual-chat")
    assert r["ok"] is False
    assert "held_for_review" in r
    assert r.get("refused_by") is None
    assert stub_github.calls == []


def test_write_tool_is_in_schedule_held_tools():
    """Wiring: the write tool is in SCHEDULE_HELD_TOOLS, so a
    scheduled run can never execute it."""
    assert "github_set_repo_visibility" in SCHEDULE_HELD_TOOLS


# --- (B) repo allowlist: only Teji-named repos may change -------------

def test_write_to_repo_outside_allowlist_refused_pre_request(
        tmp_path, stub_github):
    """The allowlist is the code-level scope boundary: a repo Teji
    did not name is refused BEFORE any request — no confirming GET,
    no PATCH — even when the stubbed API would allow it (a PAT
    scoped to 'all repositories' must not widen what Dot may do)."""
    stub_github.routes.update({
        ("GET", DEPLOYER_URL): (200, _repo("aurem-deployer", True)),
        ("PATCH", DEPLOYER_URL): (200, _repo("aurem-deployer", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "aurem-deployer", "visibility": "public"})
    assert r["ok"] is False
    assert "allowlist" in r["error"]
    assert "aurem-deployer" in r["error"]
    assert stub_github.calls == []
    assert stub_github.patch_calls() == []


def test_write_with_empty_allowlist_refused(tmp_path, stub_github):
    """Fail closed by default: with no allowlist configured (the
    out-of-the-box state) EVERY visibility change is refused — the
    tool does nothing until Teji names repos in
    GITHUB_VISIBILITY_REPOS."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is False
    assert "allowlist" in r["error"]
    assert stub_github.calls == []


def test_write_to_allowlisted_repo_proceeds(tmp_path, stub_github):
    """The allowlist does not break the happy path: a named repo
    still goes through the confirming GET, then exactly one PATCH,
    with the vault token on the header."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is True
    assert r["repository"]["visibility"] == "public"
    assert r["previous_visibility"] == "private"
    assert stub_github.calls[0] == ("GET", REPO_URL, None)
    assert stub_github.patch_calls() == [
        ("PATCH", REPO_URL, {"visibility": "public"})]
    assert stub_github.last_headers.get("Authorization") == (
        f"Bearer {VAULT_TOKEN}")


def test_allowlist_parsed_from_env(monkeypatch):
    """GITHUB_VISIBILITY_REPOS is comma-separated: whitespace is
    stripped, empty entries dropped, names kept exactly as given
    (case is preserved — the match is exact)."""
    monkeypatch.setenv("GITHUB_VISIBILITY_REPOS", "ora-dot, Aurem ,, ")
    s = Settings.from_env()
    assert s.github_visibility_repos == frozenset({"ora-dot", "Aurem"})
    monkeypatch.delenv("GITHUB_VISIBILITY_REPOS")
    assert Settings.from_env().github_visibility_repos == frozenset()


def test_allowlist_match_is_exact_case_sensitive(tmp_path, stub_github):
    """A case variant of an allowlisted name is NOT the same repo
    for the allowlist: 'Ora-Dot' is refused even though 'ora-dot'
    is allowed (GitHub resolves names case-insensitively, so the
    check must not be looser than the name on the list)."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "Ora-Dot", "visibility": "public"})
    assert r["ok"] is False
    assert "allowlist" in r["error"]
    assert stub_github.calls == []


def test_allowlist_does_not_gate_reads(tmp_path, stub_github):
    """Reads are governed by the PAT's read scope, not the write
    allowlist: get_repo works for a repo that is NOT allowlisted
    for visibility changes, even with an empty allowlist."""
    stub_github.routes.update({
        ("GET", DEPLOYER_URL): (200, _repo("aurem-deployer", True)),
    })
    db, settings = _setup(tmp_path, env_token="stub-env-token-aaa111")
    r = run_tool(db, settings, "github_get_repo",
                 {"repo": "aurem-deployer"})
    assert r["ok"] is True
    assert r["repository"]["name"] == "aurem-deployer"


# --- (C) "." / ".." are not repo names ---------------------------------

def test_dot_and_dotdot_repo_names_refused_pre_request(
        tmp_path, stub_github):
    """'.' and '..' pass the name regex (dots are in the class), so
    they must be rejected explicitly — before any request, like
    every other non-segment name. Before the fix they reached the
    API and only failed there with a 404."""
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    for bad in (".", ".."):
        r = run_tool(db, settings, "github_set_repo_visibility",
                     {"repo": bad, "visibility": "private"})
        assert r["ok"] is False, bad
        assert r["error"].startswith("a repository name is one name"), bad
    assert stub_github.calls == []


def test_dot_and_dotdot_refused_for_reads_too(tmp_path, stub_github):
    """The same hole exists on the read path (get_repo): '.' / '..'
    must be refused pre-request there as well."""
    db, settings = _setup(tmp_path, env_token="stub-env-token-aaa111")
    for bad in (".", ".."):
        r = run_tool(db, settings, "github_get_repo", {"repo": bad})
        assert r["ok"] is False, bad
        assert r["error"].startswith("a repository name is one name"), bad
    assert stub_github.calls == []


# --- (D) connected-services line tells the truth ------------------------

def test_connected_line_names_write_capability_when_vault_pat_present(
        tmp_path):
    """With ONLY a vault PAT (no env token) the model must be told
    GitHub is connected AND that it can change visibility — every
    change needs an approval card first. Before the fix the line
    said 'not connected' (it only looked at the env token) while a
    write could run."""
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    line = agent.connected_services_text(settings, db)
    assert "GitHub: connected" in line
    assert "read-only" not in line.split("GitHub:")[1].split("\n")[0]
    assert "visibility" in line
    assert "approv" in line.lower()
    assert VAULT_TOKEN not in line


def test_connected_line_read_only_when_only_env_token(tmp_path):
    """With ONLY an env token the line stays read-only: reads work,
    the write tool cannot run (no vault PAT)."""
    db, settings = _setup(tmp_path, env_token="stub-env-token-aaa111")
    line = agent.connected_services_text(settings, db)
    assert "GitHub: connected" in line
    assert "read-only" in line.split("GitHub:")[1].split("\n")[0]


def test_connected_line_not_connected_when_no_token_at_all(tmp_path):
    """Neither token: the line says not connected, and names no
    write capability."""
    db, settings = _setup(tmp_path)
    line = agent.connected_services_text(settings, db)
    assert "GitHub: not connected" in line


# --- (E) org lock: no call can escape AuremHQ ---------------------------

def test_write_cannot_escape_org(tmp_path, stub_github):
    """A repo name that belongs to nobody here ('someone-elses-repo')
    is still confined to AuremHQ: the GET goes to
    /repos/AuremHQ/<name>, 404s there, and no PATCH is ever sent.
    The client has no parameter that can point it at another org."""
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"someone-elses-repo"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "someone-elses-repo", "visibility": "public"})
    assert r["ok"] is False
    assert "404" in r["error"]
    assert stub_github.calls == [
        ("GET", ("https://api.github.com/repos/AuremHQ/"
                 "someone-elses-repo"), None)]
    assert stub_github.patch_calls() == []


def test_list_repos_calls_only_the_aurem_hq_org(tmp_path, stub_github):
    """list_repos calls exactly one URL: the AuremHQ org list. The
    tool cannot list any other org's or user's repositories."""
    stub_github.routes.update({
        ("GET", ("https://api.github.com/orgs/AuremHQ/repos"
                 "?per_page=100&type=all")): (
            200, [_repo("ora-dot", True), _repo("Aurem", False)]),
    })
    db, settings = _setup(tmp_path, env_token="stub-env-token-aaa111")
    r = run_tool(db, settings, "github_list_repos", {})
    assert r["ok"] is True
    assert [repo["name"] for repo in r["repositories"]] == [
        "ora-dot", "Aurem"]
    assert len(stub_github.calls) == 1
    assert stub_github.calls[0][1].startswith(
        "https://api.github.com/orgs/AuremHQ/")


# --- (F) no client-side throttle (documents the gap) --------------------

def test_rapid_reads_are_not_throttled_client_side(tmp_path, stub_github):
    """Documents current behaviour: the client sends every read at
    once — there is no client-side rate limit. Five rapid
    list_repos calls all reach the stub. GitHub's own server-side
    limits are the only backstop today; a client throttle is
    recorded as scope-of-improvement, not built in this task."""
    stub_github.routes.update({
        ("GET", ("https://api.github.com/orgs/AuremHQ/repos"
                 "?per_page=100&type=all")): (200, [_repo("ora-dot", True)]),
    })
    db, settings = _setup(tmp_path, env_token="stub-env-token-aaa111")
    for _ in range(5):
        r = run_tool(db, settings, "github_list_repos", {})
        assert r["ok"] is True
    assert len(stub_github.calls) == 5


# --- (G) model path: the wired write tool reaches the card -------------

def test_write_tool_reaches_approval_card_under_general_assistant(
        tmp_path, stub_github):
    """The model path is live (general-assistant.json lists the
    tool): a chat call under general-assistant opens the approval
    card naming the exact repo + visibility, and makes zero API
    calls — the skill allowlist must not block it, the gate must."""
    stub_github.routes.update(_success_routes())
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          allow_repos={"ora-dot"})
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.chat(run_id="a0-run-1"),
                 skill="general-assistant")
    assert r["ok"] is False
    assert "needs approval" in r["error"]
    assert r.get("approval_id")
    assert "ora-dot" in r["approval"]["what"]
    assert "public" in r["approval"]["what"]
    assert stub_github.calls == []
