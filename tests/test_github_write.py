"""T5-write — GitHub WRITE tool: change a repo's visibility.

Acceptance tests (TDD red first). The GitHub API is stubbed at the
transport edge and the PAT is a stubbed vault login — no real token,
no real network call, ever. The PAT lives in the vault (site
"github.com"), never in config/env: an env token alone must NOT
make the write tool run, and when both exist the vault token is the
one sent.

Gate: the tool is in gates.MUTATING_TOOLS, so a chat call without
approval opens an approval card and makes zero API calls; approving
executes it once. It is also in NEVER_AUTO_RUN: no autonomy mode
ever runs it without a card.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, gates, github, skills, vault
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool

VAULT_TOKEN = "stub-vault-pat-xyz789"
ENV_TOKEN = "stub-env-token-aaa111"
ORG = "AuremHQ"
REPO_URL = f"https://api.github.com/repos/{ORG}/ora-dot"
AUREM_URL = f"https://api.github.com/repos/{ORG}/Aurem"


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
    (status, json) out. Records every call (method, url, payload)
    + the auth header, so tests can prove which token was sent, that
    the confirming GET ran before the PATCH, and that a refused call
    made zero requests."""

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
    """Install a stub transport for one test, always clear it after —
    a leaked stub would hide a real-network bug in the next test."""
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
    # A0 scope audit: the write allowlist defaults to the two repos
    # this file exercises, so these tests keep testing the write
    # flow (not the allowlist — that is test_github_write_scope.py).
    settings.github_visibility_repos = frozenset(
        {"Aurem", "ora-dot"} if allow_repos is None else allow_repos)
    return db, settings


def _get_route(url, repo):
    return {(("GET", url)): (200, repo)}


# --- (1) happy path: public <-> private, exactly what the API returns --

def test_set_visibility_public_to_private_succeeds(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", AUREM_URL): (200, _repo("Aurem", False)),
        ("PATCH", AUREM_URL): (200, _repo("Aurem", True)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "Aurem", "visibility": "private"})
    assert r["ok"] is True
    assert r["repository"]["name"] == "Aurem"
    assert r["repository"]["visibility"] == "private"
    assert r["repository"]["private"] is True
    assert r["previous_visibility"] == "public"
    # The confirming GET ran first, then exactly one PATCH.
    assert stub_github.calls[0] == ("GET", AUREM_URL, None)
    assert stub_github.patch_calls() == [
        ("PATCH", AUREM_URL, {"visibility": "private"})]
    assert len(stub_github.calls) == 2
    assert stub_github.last_headers.get("Authorization") == (
        f"Bearer {VAULT_TOKEN}")


def test_set_visibility_private_to_public_succeeds(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is True
    assert r["repository"]["visibility"] == "public"
    assert r["previous_visibility"] == "private"
    assert stub_github.patch_calls() == [
        ("PATCH", REPO_URL, {"visibility": "public"})]


# --- (2) no-op: already that visibility -> plain result, no PATCH ------

def test_noop_already_private_makes_no_write_call(tmp_path, stub_github):
    stub_github.routes.update(_get_route(REPO_URL, _repo("ora-dot", True)))
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "private"})
    assert r["ok"] is True
    assert r.get("already") is True
    assert "already private" in r.get("message", "")
    assert r["repository"]["visibility"] == "private"
    # The confirming GET ran (so the no-op check is real); no PATCH.
    assert len(stub_github.calls) == 1
    assert stub_github.patch_calls() == []


def test_noop_already_public_makes_no_write_call(tmp_path, stub_github):
    stub_github.routes.update(_get_route(AUREM_URL, _repo("Aurem", False)))
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "Aurem", "visibility": "public"})
    assert r["ok"] is True
    assert r.get("already") is True
    assert "already public" in r.get("message", "")
    assert stub_github.patch_calls() == []


# --- (3) validation before any request ----------------------------------

def test_bad_visibility_refused_pre_request(tmp_path, stub_github):
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    for bad in ("hidden", "PUBLIC", "Private", "", "private "):
        r = run_tool(db, settings, "github_set_repo_visibility",
                     {"repo": "ora-dot", "visibility": bad})
        assert r["ok"] is False, bad
        # The exact validation message — an "unknown tool" error must
        # not satisfy this test (it would pass vacuously pre-fix).
        assert r["error"] == "visibility must be 'public' or 'private'", bad
    assert stub_github.calls == []


def test_bad_repo_name_refused_pre_request(tmp_path, stub_github):
    """A repo name is one path segment: '../x', 'a/b', or a URL must
    be refused before any request — no path traversal, no SSRF via
    a crafted name smuggled into the API path."""
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    for bad in ("", "../secret", "a/b", "ora-dot/../x",
                "https://api.github.com/repos/x/y", "ora-dot?x=1"):
        r = run_tool(db, settings, "github_set_repo_visibility",
                     {"repo": bad, "visibility": "private"})
        assert r["ok"] is False, bad
        # The exact name-validation message — not a generic error.
        assert r["error"].startswith("a repository name is one name"), bad
    assert stub_github.calls == []


# --- (4) token comes from the vault only ---------------------------------

def test_token_missing_returns_not_connected(tmp_path, stub_github):
    """No vault login: plain "not connected" — no crash, no API call,
    no refusal sentence."""
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "private"})
    assert r["ok"] is False
    assert "not connected" in r["error"].lower()
    assert "repository" not in r
    assert stub_github.calls == []


def test_env_token_alone_is_not_used(tmp_path, stub_github):
    """An env/config token must NOT make the write tool run: the PAT
    is read from the vault, never from config/env."""
    db, settings = _setup(tmp_path, env_token=ENV_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "private"})
    assert r["ok"] is False
    assert "not connected" in r["error"].lower()
    assert stub_github.calls == []


def test_vault_token_used_not_env_token(tmp_path, stub_github):
    """Both tokens present: the Authorization header carries the
    vault token, never the env token."""
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN,
                          env_token=ENV_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is True
    assert stub_github.last_headers.get("Authorization") == (
        f"Bearer {VAULT_TOKEN}")
    assert ENV_TOKEN not in json.dumps(r)


# --- (5) token without access -> fail closed, no partial change ---------

def test_patch_403_fails_closed(tmp_path, stub_github):
    """Stubbed 403 on the PATCH: the token lacks Administration
    (write) on this repo — fail closed, no repository in the result,
    no partial change reported."""
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (
            403, {"message": "Resource not accessible by integration"}),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is False
    assert "403" in r["error"]
    assert "repository" not in r
    assert len(stub_github.patch_calls()) == 1


def test_get_403_fails_closed_without_patch(tmp_path, stub_github):
    """Stubbed 403 on the confirming GET: fail closed before any
    write is attempted."""
    stub_github.routes.update({
        ("GET", REPO_URL): (
            403, {"message": "Resource not accessible by integration"}),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is False
    assert "403" in r["error"]
    assert stub_github.patch_calls() == []


def test_get_404_fails_closed_without_patch(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", REPO_URL): (404, {"message": "Not Found"}),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is False
    assert "404" in r["error"]
    assert "repository" not in r
    assert stub_github.patch_calls() == []


# --- (6) approval gating: no card, no call -------------------------------

def test_chat_call_without_approval_opens_card_and_makes_no_call(
        tmp_path, stub_github):
    """A chat-originated write with no approval does NOT run: the
    gate opens a pending approval card naming the exact repo +
    target visibility, and the stub records zero API calls."""
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.chat(run_id="t5w-run-1"))
    assert r["ok"] is False
    assert "needs approval" in r["error"]
    assert r.get("approval_id")
    approval = r["approval"]
    assert approval["tool"] == "github_set_repo_visibility"
    assert "ora-dot" in approval["what"]
    assert "public" in approval["what"]
    assert VAULT_TOKEN not in json.dumps(approval)
    assert stub_github.calls == []


def test_approved_call_executes_exactly_once(tmp_path, stub_github):
    """The happy path of the gate: propose, approve, run — the
    visibility changes once, and the stored approval result is the
    API's answer."""
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.chat(run_id="t5w-run-2"))
    assert r["ok"] is False
    assert stub_github.calls == []
    out = gates.approve(db, settings, r["approval_id"], actor="user",
                        executor=lambda t, a: run_tool(
                            db, settings, t, a,
                            gate=gates.Gate(origin="approved")))
    assert out["ok"] is True
    assert out["result"]["ok"] is True
    assert out["result"]["repository"]["visibility"] == "public"
    assert len(stub_github.patch_calls()) == 1
    assert VAULT_TOKEN not in json.dumps(out)


def test_never_auto_run_under_run_everything(tmp_path):
    """Teji's decision: no auto-run, in any mode. Even with the
    autonomy mode set to run-everything, this tool may not run
    without a card — while an ordinary reversible write may."""
    db, _settings = _setup(tmp_path)
    assert "github_set_repo_visibility" in gates.NEVER_AUTO_RUN
    assert gates.set_autonomy_mode(db, "run-everything")["ok"] is True
    assert gates.auto_run_allowed(
        db, "github_set_repo_visibility",
        {"repo": "ora-dot", "visibility": "public"}) is False
    assert gates.auto_run_allowed(
        db, "write_file", {"path": "x.txt", "content": "y"}) is True


# --- (7) token never leaks into results or the audit log -----------------

def test_token_never_in_result_or_audit(tmp_path, stub_github):
    stub_github.routes.update({
        ("GET", REPO_URL): (200, _repo("ora-dot", True)),
        ("PATCH", REPO_URL): (200, _repo("ora-dot", False)),
    })
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"})
    assert r["ok"] is True
    assert VAULT_TOKEN not in json.dumps(r)
    for ev in audit.list_events(db):
        assert VAULT_TOKEN not in (ev.get("detail") or "")
        assert VAULT_TOKEN not in (ev.get("target") or "")


def test_token_never_in_approval_record(tmp_path, stub_github):
    """The approval row stores the args (repo + visibility) — the
    token is read at execution time, never stored on the card."""
    db, settings = _setup(tmp_path, vault_token=VAULT_TOKEN)
    r = run_tool(db, settings, "github_set_repo_visibility",
                 {"repo": "ora-dot", "visibility": "public"},
                 gate=gates.Gate.chat(run_id="t5w-run-3"))
    assert r["ok"] is False
    stored = gates.get_approval(db, r["approval_id"], settings)
    assert VAULT_TOKEN not in json.dumps(stored)
    assert stored["args"] == {"repo": "ora-dot", "visibility": "public"}


# --- (8) wiring: schema + KNOWN_TOOLS + gate + capability words ---------

def test_write_tool_is_registered_mutating_and_gated():
    """The tool exists in the schema list and in KNOWN_TOOLS (so a
    skill JSON may list it), is in MUTATING_TOOLS (so the chat gate
    holds it), is in NEVER_AUTO_RUN (no mode auto-runs it), and has
    plain capability words for the model."""
    names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert "github_set_repo_visibility" in names
    assert "github_set_repo_visibility" in skills.KNOWN_TOOLS
    assert "github_set_repo_visibility" in gates.MUTATING_TOOLS
    assert "github_set_repo_visibility" in gates.NEVER_AUTO_RUN
    words = agent._TOOL_CAPABILITY_WORDS["github_set_repo_visibility"]
    assert "visibility" in words
    assert "approval" in words


def test_vault_github_token_read_path(tmp_path):
    """vault.get_github_token: the stored PAT comes back for the
    github.com login; None when no such login exists — the write
    handler's token source, tested directly."""
    db, _settings = _setup(tmp_path)
    assert vault.get_github_token(db, tmp_path) is None
    vault.create_login(db, tmp_path, "github.com", "TjSandhu",
                       VAULT_TOKEN)
    assert vault.get_github_token(db, tmp_path) == VAULT_TOKEN
    # The newest login for the site wins.
    vault.create_login(db, tmp_path, "github.com", "TjSandhu",
                       "stub-vault-pat-second")
    assert vault.get_github_token(db, tmp_path) == "stub-vault-pat-second"
