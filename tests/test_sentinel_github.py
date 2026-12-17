"""Sentinel S1 — GitHub DRAFT PR lane (mock HTTP only).

No real token, no real network: the transport edge is stubbed with
the same (method, url, headers, payload) -> (status, json) shape as
github.py, and the PAT is a stubbed vault login / env setting.

Pinned contract:
- branch is exactly ``selffix/<fingerprint>``
- files land as ONE commit via git blobs -> tree -> commit -> ref
- the PR is opened with ``draft: True`` and NOTHING here can merge
  (no /merge call, ever, on any path)
- 429 (or a 403 rate-limit answer) stops the run at once: no
  further request, no retry
- token route: vault PAT first, env token only as fallback; the
  token never appears in a result, an audit entry, or file content
- dry-run makes zero requests and needs no token
"""

import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import sentinel_github, vault
from ora_dot.config import Settings
from ora_dot.database import Database

VAULT_TOKEN = "vault-pat-FAKE-sentinel-s1"
ENV_TOKEN = "env-token-FAKE-sentinel-s1"
FP = "0123456789abcdef"
BRANCH = f"selffix/{FP}"
API = "https://api.github.com/repos/AuremHQ/ora-dot"
BASE_SHA = "a" * 40
BASE_TREE = "b" * 40
COMMIT_SHA = "c" * 40


class StubTransport:
    """Routes (method, url) -> (status, json) or a callable.
    Records every call + headers so tests can prove order, the
    draft flag, which token was sent, and that a stopped run made
    no further request."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []
        self.headers = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, payload))
        self.headers.append(dict(headers or {}))
        route = self.routes.get((method, url))
        if route is None:
            return 404, {"message": "Not Found"}
        if callable(route):
            return route(method, url, payload)
        return route

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def urls(self):
        return [c[1] for c in self.calls]


def happy_routes():
    return {
        ("GET", f"{API}/pulls?head=AuremHQ:{BRANCH}&state=open"):
            (200, []),
        ("GET", f"{API}/branches/main"): (200, {
            "name": "main",
            "commit": {"sha": BASE_SHA,
                       "commit": {"tree": {"sha": BASE_TREE}}}}),
        ("GET", f"{API}/git/ref/heads/{BRANCH}"):
            (404, {"message": "Not Found"}),
        ("POST", f"{API}/git/refs"): (201, {
            "ref": f"refs/heads/{BRANCH}",
            "object": {"sha": BASE_SHA}}),
        ("POST", f"{API}/git/blobs"): (201, {"sha": "d" * 40}),
        ("POST", f"{API}/git/trees"): (201, {"sha": "e" * 40}),
        ("POST", f"{API}/git/commits"): (201, {"sha": COMMIT_SHA}),
        ("PATCH", f"{API}/git/refs/heads/{BRANCH}"): (200, {
            "ref": f"refs/heads/{BRANCH}",
            "object": {"sha": COMMIT_SHA}}),
        ("POST", f"{API}/pulls"): (201, {
            "number": 999, "draft": True, "state": "open",
            "html_url": "https://github.com/AuremHQ/ora-dot/pull/999",
            "head": {"ref": BRANCH}, "base": {"ref": "main"}}),
    }


def make(tmp_path, transport, vault_token=VAULT_TOKEN, env_token=None,
         audit=None, **kw):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    if vault_token is not None:
        r = vault.create_login(db, tmp_path, "github.com", "TjSandhu",
                               vault_token)
        assert r["ok"] is True
    if env_token is not None:
        settings.github_token = env_token
    client = sentinel_github.SentinelGitHub(
        settings=settings, db=db, transport=transport,
        audit_log=audit, **kw)
    return client


def open_pr(client, **over):
    args = {"fingerprint": FP, "title": "Fix the thing",
            "body": "Reproduced + confirmed by CI.",
            "files": {"backend/ora_dot/fix.py": "x = 1  # ünïcode\n"}}
    args.update(over)
    return client.open_draft_pr(**args)


# --- happy path ------------------------------------------------------

def test_draft_pr_happy_path_order_and_payloads(tmp_path):
    t = StubTransport(happy_routes())
    audit = []
    r = open_pr(make(tmp_path, t, audit=audit.append))
    assert r["ok"] is True, r
    assert r["draft"] is True
    assert r["branch"] == BRANCH
    assert r["pr_number"] == 999
    assert r["pr_url"].endswith("/pull/999")
    assert r["commit_sha"] == COMMIT_SHA
    seq = [(m, u.replace(API, "")) for m, u, _ in t.calls]
    assert seq == [
        ("GET", f"/pulls?head=AuremHQ:{BRANCH}&state=open"),
        ("GET", "/branches/main"),
        ("GET", f"/git/ref/heads/{BRANCH}"),
        ("POST", "/git/refs"),
        ("POST", "/git/blobs"),
        ("POST", "/git/trees"),
        ("POST", "/git/commits"),
        ("PATCH", f"/git/refs/heads/{BRANCH}"),
        ("POST", "/pulls"),
    ]
    payload = {u.replace(API, ""): p for _, u, p in t.calls if p}
    assert payload["/git/refs"] == {
        "ref": f"refs/heads/{BRANCH}", "sha": BASE_SHA}
    blob = payload["/git/blobs"]
    assert blob["encoding"] == "base64"
    assert base64.b64decode(blob["content"]).decode() == \
        "x = 1  # ünïcode\n"
    assert payload["/git/trees"] == {
        "base_tree": BASE_TREE,
        "tree": [{"path": "backend/ora_dot/fix.py", "mode": "100644",
                  "type": "blob", "sha": "d" * 40}]}
    commit = payload["/git/commits"]
    assert commit["tree"] == "e" * 40
    assert commit["parents"] == [BASE_SHA]
    assert FP in commit["message"]
    assert payload[f"/git/refs/heads/{BRANCH}"] == {
        "sha": COMMIT_SHA, "force": False}
    pr = payload["/pulls"]
    assert pr["draft"] is True
    assert pr["head"] == BRANCH and pr["base"] == "main"
    assert "Fix the thing" in pr["title"]
    assert FP in pr["body"]
    # Vault PAT sent as Bearer; token nowhere in result or audit.
    assert all(h.get("Authorization") == f"Bearer {VAULT_TOKEN}"
               for h in t.headers)
    assert VAULT_TOKEN not in json.dumps(r)
    assert audit and all(e["actor"] == "selffix-sentinel"
                         for e in audit)
    assert VAULT_TOKEN not in json.dumps(audit)
    assert "ünïcode" not in json.dumps(audit)  # content-free audit


def test_never_merge_on_any_path(tmp_path):
    t = StubTransport(happy_routes())
    assert open_pr(make(tmp_path, t))["ok"] is True
    assert not any("/merge" in u for u in t.urls())
    assert {m for m, _, _ in t.calls} <= {"GET", "POST", "PATCH"}


def test_multiple_files_one_commit(tmp_path):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t), files=[
        {"path": "a.py", "content": "a=1\n"},
        {"path": f"tests/test_regression_{FP}.py", "content": b"def test_a(): pass\n"},
    ])
    assert r["ok"] is True, r
    trees = [p for m, u, p in t.calls if u.endswith("/git/trees")]
    assert [e["path"] for e in trees[0]["tree"]] == \
        ["a.py", f"tests/test_regression_{FP}.py"]
    commits = [p for m, u, p in t.calls if u.endswith("/git/commits")]
    assert len(commits) == 1


# --- dry-run ----------------------------------------------------------

def test_dry_run_zero_calls_no_token_needed(tmp_path):
    t = StubTransport(happy_routes())
    client = make(tmp_path, t, vault_token=None, dry_run=True)
    r = open_pr(client)
    assert r["ok"] is True and r["dry_run"] is True
    assert r["branch"] == BRANCH and r["draft"] is True
    assert r["files"] == ["backend/ora_dot/fix.py"]
    assert t.calls == []


def test_dry_run_per_call_flag(tmp_path):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t), dry_run=True)
    assert r["ok"] is True and r["dry_run"] is True
    assert t.calls == []


# --- token route -------------------------------------------------------

def test_no_token_not_connected_zero_calls(tmp_path):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t, vault_token=None))
    assert r["ok"] is False and r["not_connected"] is True
    assert r["setup_steps"]
    assert t.calls == []


def test_vault_token_wins_over_env(tmp_path):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t, env_token=ENV_TOKEN))
    assert r["ok"] is True
    assert all(h.get("Authorization") == f"Bearer {VAULT_TOKEN}"
               for h in t.headers)
    assert ENV_TOKEN not in json.dumps(r)


def test_env_token_fallback_when_no_vault(tmp_path):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t, vault_token=None,
                     env_token=ENV_TOKEN))
    assert r["ok"] is True, r
    assert all(h.get("Authorization") == f"Bearer {ENV_TOKEN}"
               for h in t.headers)


# --- rate limit: stop, no retry, no further request -------------------

def test_429_stops_immediately(tmp_path):
    routes = happy_routes()
    routes[("POST", f"{API}/git/blobs")] = (
        429, {"message": "API rate limit exceeded"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False and r["rate_limited"] is True
    assert r["stopped"] is True
    # Branch was created, then the blob call hit 429: nothing after.
    assert t.calls[-1][1].endswith("/git/blobs")
    assert not any(u.endswith(("/git/trees", "/git/commits", "/pulls"))
                   for u in t.urls())


def test_403_rate_limit_message_stops(tmp_path):
    routes = happy_routes()
    routes[("GET", f"{API}/branches/main")] = (
        403, {"message": "You have exceeded a secondary rate limit"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False and r["rate_limited"] is True
    assert len(t.calls) == 2  # pulls check, then the stopped call
    assert t.writes() == []


def test_403_permission_fails_closed_no_retry(tmp_path):
    routes = happy_routes()
    routes[("POST", f"{API}/git/refs")] = (
        403, {"message": "Resource not accessible by integration"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False and r["auth_failed"] is True
    assert t.calls[-1][1].endswith("/git/refs")
    assert len([c for c in t.calls if c[1].endswith("/git/refs")]) == 1


# --- idempotency / existing state --------------------------------------

def test_existing_open_pr_returned_no_writes(tmp_path):
    routes = happy_routes()
    routes[("GET", f"{API}/pulls?head=AuremHQ:{BRANCH}&state=open")] = (
        200, [{"number": 42, "draft": True, "state": "open",
               "html_url":
                   "https://github.com/AuremHQ/ora-dot/pull/42"}])
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is True and r["already_exists"] is True
    assert r["pr_number"] == 42
    assert t.writes() == []


def test_existing_diverged_branch_no_pr_fails_closed(tmp_path):
    routes = happy_routes()
    routes[("GET", f"{API}/git/ref/heads/{BRANCH}")] = (
        200, {"ref": f"refs/heads/{BRANCH}",
              "object": {"sha": "f" * 40}})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False
    assert "already exists" in r["error"]
    assert t.writes() == []


def test_branch_at_base_is_reused_resume(tmp_path):
    routes = happy_routes()
    routes[("GET", f"{API}/git/ref/heads/{BRANCH}")] = (
        200, {"ref": f"refs/heads/{BRANCH}",
              "object": {"sha": BASE_SHA}})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is True, r
    assert not any(u.endswith("/git/refs") and m == "POST"
                   for m, u, _ in t.calls)


def test_missing_base_branch_no_writes(tmp_path):
    routes = happy_routes()
    routes[("GET", f"{API}/branches/main")] = (
        404, {"message": "Branch not found"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False
    assert t.writes() == []


def test_pr_not_draft_is_reported_not_hidden(tmp_path):
    routes = happy_routes()
    routes[("POST", f"{API}/pulls")] = (201, {
        "number": 7, "draft": False, "state": "open",
        "html_url": "https://github.com/AuremHQ/ora-dot/pull/7"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is False and r["draft_not_confirmed"] is True
    assert r["pr_number"] == 7
    assert not any("/merge" in u for u in t.urls())


# --- validation / abuse (zero calls on every refusal) ------------------

def _refused(tmp_path, **over):
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t), **over)
    assert r["ok"] is False, r
    assert t.calls == [], t.calls
    return r


def test_bad_fingerprints_refused(tmp_path):
    for fp in ("../etc", "a/b", "", "x", "a b", "-lead", "a..b",
               "z" * 100):
        _refused(tmp_path, fingerprint=fp)


def test_bad_file_paths_refused(tmp_path):
    for path in ("../evil.py", "/abs.py", "a/../../b.py", "a\\b.py",
                 ".env", "config/.env.local", "keys/id_rsa",
                 "cert.pem", ".github/workflows/ci.yml", ""):
        _refused(tmp_path, files={path: "x=1\n"})


def test_empty_and_duplicate_files_refused(tmp_path):
    _refused(tmp_path, files={})
    _refused(tmp_path, files=[])
    _refused(tmp_path, files=[{"path": "a.py", "content": "1"},
                              {"path": "a.py", "content": "2"}])
    _refused(tmp_path, files={"a.py": None})


def test_secret_in_file_content_refused(tmp_path):
    fake = "ghp_" + "A" * 36
    r = _refused(tmp_path, files={"a.py": f"TOKEN = '{fake}'\n"})
    assert fake not in json.dumps(r)
    _refused(tmp_path, files={"a.py": f"key = '{VAULT_TOKEN}'\n"})


def test_oversize_refused(tmp_path):
    _refused(tmp_path, files={"a.py": "x" * 300_000})
    many = {f"f{i}.py": "x=1\n" for i in range(60)}
    _refused(tmp_path, files=many)


def test_bad_repo_and_base_refused(tmp_path):
    _refused(tmp_path, repo="../ora-dot")
    _refused(tmp_path, repo="a/b/c")
    _refused(tmp_path, base="../main")
    _refused(tmp_path, base="-evil")


def test_secret_in_title_body_scrubbed_not_sent(tmp_path):
    fake = "sk-" + "B" * 24
    t = StubTransport(happy_routes())
    r = open_pr(make(tmp_path, t), title=f"Fix {fake}",
                body=f"log said {fake}")
    assert r["ok"] is True, r
    sent = json.dumps([p for _, _, p in t.calls])
    assert fake not in sent
    assert fake not in json.dumps(r)


def test_pr_create_422_race_returns_existing(tmp_path):
    routes = happy_routes()
    seen = {"n": 0}

    def pulls_get(method, url, payload):
        seen["n"] += 1
        if seen["n"] == 1:
            return 200, []
        return 200, [{"number": 55, "draft": True, "state": "open",
                      "html_url": "https://github.com/AuremHQ/"
                                  "ora-dot/pull/55"}]

    routes[("GET", f"{API}/pulls?head=AuremHQ:{BRANCH}&state=open")] = \
        pulls_get
    routes[("POST", f"{API}/pulls")] = (
        422, {"message": "Validation Failed: pull request already "
                         "exists"})
    t = StubTransport(routes)
    r = open_pr(make(tmp_path, t))
    assert r["ok"] is True and r["already_exists"] is True
    assert r["pr_number"] == 55
    assert not any("/merge" in u for u in t.urls())


def test_branch_name_helper():
    assert sentinel_github.branch_name(FP) == BRANCH
    assert sentinel_github.branch_name("../x") is None
