"""Sentinel S1 — open a DRAFT pull request for a self-fix. Nothing else.

S0 (sentinel.py) only observes and records a waiting job. This is the
S1 GitHub link: given a job fingerprint and the fix files, it

1. creates branch ``selffix/<fingerprint>`` from the base branch,
2. commits the files as ONE commit through the GitHub git-data API
   (blobs -> tree -> commit -> ref update, ``force: False``),
3. opens the PR with ``draft: True``.

Hard rules, enforced in code, not by convention:

- DRAFT only, NEVER merge. There is no merge (or close, or delete,
  or force-push) call anywhere in this module. Merging is Teji's,
  per PR, in GitHub.
- Rate limit = full stop. A 429, or a 403 whose message says rate
  limit / abuse detection, ends the run immediately: no retry, no
  further request. Every other failure also stops the run — each
  API call is attempted exactly once.
- Token route: the vault PAT first (``vault.get_github_token``,
  site ``github.com`` — the existing write route in tools.py), the
  env token (``Settings.github_token`` / ``GITHUB_TOKEN``) only as
  fallback. The token travels only as a Bearer header: never in a
  result, an audit entry, a log line (this module does not log),
  a commit, or a PR title/body (those are scrubbed; file content
  carrying a secret shape or the token itself is refused).
- Dry-run: returns the exact plan and makes ZERO requests; it does
  not even resolve a token.
- Idempotent on the fingerprint: an already-open PR for
  ``selffix/<fp>`` is returned as-is with zero writes; a diverged
  branch with no PR fails closed for a human look; a branch still
  sitting at the base sha (a previous run stopped early) is reused.
- Refused before any request: bad fingerprint / repo / base, path
  traversal, secret-shaped paths (.env, keys, credentials), CI
  workflow paths (a self-fix must not rewrite the gates that judge
  it), existing eval paths (v5 eval lock: sirf apni nayi
  tests/test_regression_<fp>.py ja sakti hai), duplicate/empty
  file lists, oversize files.

Transport follows github.py: ``request(method, url, headers,
payload) -> (status, json)``, injectable for tests; production uses
the same httpx transport (30s timeout, ``trust_env=False``). Every
method returns ``{"ok": ...}`` and never raises for a GitHub-side
failure. Audit entries (optional callback, same shape as
sentinel.py) carry actor ``selffix-sentinel`` and are content-free:
branch, repo, file count, PR number — never file content or token.

NOT wired into tools.py / the agent in this lane: creating a PR is a
mutating external action, so the caller lane must put it behind the
same approval gate as other writes (gates.MUTATING_TOOLS) before a
model can reach it. State: CODE EXISTS + WIRED in tests (mock HTTP);
PROVEN needs one real draft PR on the PC with Teji's PAT.
"""

import base64
import contextlib
import os
import re
from urllib.parse import quote

from . import github
from .audit import redact
from .sentinel import ACTOR
from .sentinel_fix import is_eval_path, regression_path

API_BASE = github.API_BASE
DEFAULT_OWNER = github.ORG
DEFAULT_REPO = "ora-dot"
DEFAULT_BASE = "main"

_MAX_FILES = 50
_MAX_FILE_BYTES = 256_000
_MAX_TOTAL_BYTES = 1_000_000
_MAX_TITLE = 200
_MAX_BODY = 8_000

# Draft-PR lane needs WRITE scope; github.SETUP_STEPS is the
# read-only scan lane and would leave this lane blocked.
WRITE_SETUP_STEPS = [
    ("GitHub par fine-grained token banao: "
     "https://github.com/settings/personal-access-tokens/new"),
    ("Resource owner me AuremHQ organisation chuno, Repository "
     "access me sirf ora-dot chuno"),
    ("Permissions: Contents = Read and write, Pull requests = "
     "Read and write (read-only token se draft PR nahi banega; "
     "Metadata read apne aap aa jata hai)"),
    ("Token chat me kabhi mat bhejo: Dot chat me "
     "request_credential card (service github, kind pat) se do, "
     "ya Settings ke Secrets/vault me github.com naam se save "
     "karo"),
    ("Agar org approval maange to AuremHQ org owner se approve "
     "karwao, phir open_draft_from_artifact dobara chalao — "
     "duplicate draft nahi banega"),
]

_FP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{3,63}$")
# Same secret shapes sentinel.py scrubs, plus classic PAT prefixes.
_TOKEN_SHAPE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|"
    r"gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"odd_[A-Za-z0-9_-]{8,})\b")
_SECRET_BASENAME = re.compile(
    r"(?i)^(\.env(\..*)?|id_(rsa|ed25519|ecdsa|dsa)(\..*)?|"
    r"credentials(\..*)?|.*\.(pem|key|p12|pfx))$")


def branch_name(fingerprint) -> str | None:
    """``selffix/<fp>`` for a sane fingerprint, else None.

    Sentinel fingerprints are 16 hex chars; the wider alnum/-/_ set
    is accepted, but anything that could walk a ref path (slash,
    ``..``, leading dash, whitespace) is refused."""
    fp = str(fingerprint or "").strip().lower()
    if not _FP_RE.match(fp) or ".." in fp:
        return None
    return f"selffix/{fp}"


def _scrub(text, token=None) -> str:
    out = _TOKEN_SHAPE.sub("[REDACTED]", redact(str(text or "")))
    if token:
        out = out.replace(token, "[REDACTED]")
    return out


def _valid_fix_path(path: str, fingerprint=None) -> bool:
    if not github._valid_scan_path(path):
        return False
    parts = path.split("/")
    if ".ssh" in parts or ".git" in parts:
        return False
    if parts[:2] == [".github", "workflows"]:
        return False  # never rewrite the CI gates judging the fix
    if is_eval_path(path) and path != regression_path(
            str(fingerprint or "").strip().lower()):
        return False  # TEST-TOUCH: eval lock, pre-push scanner
    return not _SECRET_BASENAME.match(parts[-1])


def _normalise_files(files, fingerprint=None):
    """[(path, bytes)] or (None, error). Accepts a dict
    {path: content} or a list of {"path", "content"}; content is
    str (utf-8) or bytes. Deletions are not supported."""
    items = []
    if isinstance(files, dict):
        items = list(files.items())
    elif isinstance(files, (list, tuple)):
        for entry in files:
            if not isinstance(entry, dict):
                return None, "files list entries need path + content"
            items.append((entry.get("path"), entry.get("content")))
    if not items:
        return None, "no fix files given — nothing to commit"
    if len(items) > _MAX_FILES:
        return None, f"too many files ({len(items)} > {_MAX_FILES})"
    seen, out, total = set(), [], 0
    for path, content in items:
        path = str(path or "").strip()
        if not _valid_fix_path(path, fingerprint):
            return None, (f"TEST-TOUCH refused file path {path!r} — "
                          "repo-relative text path only, no '..', no "
                          "secret files, no .github/workflows, no "
                          "existing eval files (sirf apni nayi "
                          "regression file)")
        if path in seen:
            return None, f"duplicate file path {path!r}"
        seen.add(path)
        if isinstance(content, str):
            blob = content.encode("utf-8")
        elif isinstance(content, (bytes, bytearray)):
            blob = bytes(content)
        else:
            return None, f"file {path!r} content must be text or bytes"
        if len(blob) > _MAX_FILE_BYTES:
            return None, f"file {path!r} too large ({len(blob)} bytes)"
        total += len(blob)
        if total > _MAX_TOTAL_BYTES:
            return None, "fix files too large in total"
        if _TOKEN_SHAPE.search(blob.decode("utf-8", "ignore")):
            return None, (f"file {path!r} contains a secret-shaped "
                          "value — refused, nothing sent")
        out.append((path, blob))
    return out, None


class SentinelGitHub:
    """Draft-PR opener for one (settings, db). ``transport`` is
    injected by tests; ``token`` is an explicit token a caller has
    already resolved (vault PAT) — when absent the vault is read
    first and the env token is the fallback. ``dry_run`` plans only.
    """

    def __init__(self, settings=None, db=None, transport=None,
                 token=None, dry_run=False, audit_log=None):
        self._settings = settings
        self._db = db
        self._transport = (transport or github._FAKE_TRANSPORT
                           or github._HttpxTransport())
        self._token_override = token
        self._dry_run = bool(dry_run)
        self._audit_log = audit_log

    # -- token: vault first, env fallback, never returned/logged --
    def _resolve_token(self) -> str | None:
        if self._token_override is not None:
            return (self._token_override or "").strip() or None
        if self._db is not None and self._settings is not None:
            from . import vault as _vault

            token = _vault.get_github_token(
                self._db, self._settings.data_dir)
            if token:
                # bookkeeping only; never block the token
                with contextlib.suppress(Exception):
                    from . import credential_check

                    credential_check.touch_used(
                        self._db, _vault.GITHUB_TOKEN_SITE)
                return token
        env = ""
        if self._settings is not None:
            env = getattr(self._settings, "github_token", "") or ""
        env = env.strip() or (os.environ.get("GITHUB_TOKEN") or "").strip()
        return env or None

    def _audit(self, action, target, detail, status="ok"):
        if self._audit_log is None:
            return
        entry = {"actor": ACTOR, "kind": "sentinel_github",
                 "action": action,
                 "target": _scrub(target)[:500],
                 "detail": _scrub(detail)[:1000], "status": status}
        # audit sink must not crash the draft lane
        with contextlib.suppress(Exception):
            self._audit_log(entry)

    # -- one request, exactly one attempt, stop on any failure --
    def _call(self, token, method, url, payload, stage, expect):
        """(data, None) on an expected status, else (None, error)."""
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
        }
        try:
            status, data = self._transport.request(
                method, url, headers, payload)
        except Exception as e:  # noqa: BLE001 — a failed call is data
            return None, {"ok": False, "stopped": True, "stage": stage,
                          "error": _scrub(
                              f"could not reach GitHub at {stage}: {e}",
                              token)}
        if not isinstance(data, (dict, list)):
            data = {}
        message = ""
        if isinstance(data, dict):
            message = _scrub(data.get("message", ""), token)[:200]
        lowered = message.lower()
        if status == 429 or (status == 403 and (
                "rate limit" in lowered
                or "abuse detection" in lowered)):
            return None, {
                "ok": False, "rate_limited": True, "stopped": True,
                "stage": stage, "status": status,
                "error": f"GitHub rate limit ({status}) at {stage} — "
                         "stopped at once, no retry, no further "
                         "request. Dobara baad me try karo."}
        if status in expect:
            return data, None
        if status in (401, 403):
            return None, {
                "ok": False, "auth_failed": True, "stopped": True,
                "stage": stage, "status": status,
                "error": "github token expire/invalid hai ya "
                         "permission kam hai — GitHub refused access "
                         f"({status}) at {stage}; check the PAT scope "
                         "(Contents + Pull requests write on this "
                         "repo). Stopped, no retry.",
                "setup_steps": list(WRITE_SETUP_STEPS)}
        detail = f": {message}" if message else ""
        return None, {"ok": False, "stopped": True, "stage": stage,
                      "status": status,
                      "error": f"GitHub request failed ({status}) at "
                               f"{stage}{detail} — stopped, no retry"}

    def _existing_pr(self, token, api, owner, branch):
        """(pr_dict_or_None, error_or_None) for an open PR on branch."""
        url = (f"{api}/pulls?head={quote(owner, safe='')}:{branch}"
               "&state=open")
        data, err = self._call(token, "GET", url, None,
                               "check_existing_pr", expect=(200,))
        if err:
            return None, err
        if isinstance(data, list):
            for pr in data:
                if isinstance(pr, dict) and pr.get("number"):
                    return pr, None
        return None, None

    @staticmethod
    def _pr_result(pr, branch, repo_full, base, fp, already):
        return {"ok": True, "draft": bool(pr.get("draft")),
                "already_exists": already, "merged": False,
                "branch": branch, "repo": repo_full, "base": base,
                "fingerprint": fp, "pr_number": pr.get("number"),
                "pr_url": str(pr.get("html_url", "")),
                "state": "WIRED"}

    def open_draft_pr(self, *, fingerprint, title, body="",
                      files=None, repo=DEFAULT_REPO,
                      owner=DEFAULT_OWNER, base=DEFAULT_BASE,
                      commit_message=None, dry_run=None) -> dict:
        """Create ``selffix/<fp>``, commit ``files``, open a DRAFT PR.

        Never merges. Returns the PR identity on success, a plain
        refusal (zero requests) on bad input, or a stopped error
        naming the stage on any GitHub failure."""
        branch = branch_name(fingerprint)
        if branch is None:
            return {"ok": False, "error": "bad fingerprint — "
                    "selffix/<fp> needs 4-64 chars of a-z 0-9 - _"}
        fp = branch.split("/", 1)[1]
        parsed = github._parse_repo_arg(str(repo or ""),
                                        str(owner or ""))
        if parsed is None:
            return {"ok": False, "error": "repo ek naam hai, e.g. "
                    "'ora-dot' ya 'AuremHQ/ora-dot'"}
        owner_name, repo_name = parsed
        base = str(base or "").strip()
        if not github._valid_ref(base):
            return {"ok": False, "error": "base ek branch hai, "
                    "e.g. 'main'"}
        normalised, error = _normalise_files(files, fingerprint)
        if error:
            self._audit("open_draft_pr_refused", branch, error,
                        status="refused")
            return {"ok": False, "error": error}
        paths = [p for p, _ in normalised]
        repo_full = f"{owner_name}/{repo_name}"
        plan = {"branch": branch, "repo": repo_full, "base": base,
                "fingerprint": fp, "files": paths, "draft": True,
                "merged": False}
        if self._dry_run or dry_run:
            self._audit("open_draft_pr_dry_run", branch,
                        f"repo={repo_full} files={len(paths)}")
            return {"ok": True, "dry_run": True, **plan,
                    "steps": [
                        f"GET open PRs for head {owner_name}:{branch}",
                        f"GET base branch {base} (sha + tree)",
                        f"POST git/refs refs/heads/{branch} at base",
                        f"POST git/blobs x{len(paths)}",
                        "POST git/trees (base_tree + fix files)",
                        "POST git/commits (parent = base sha)",
                        f"PATCH git/refs/heads/{branch} force=false",
                        "POST pulls draft=true — NEVER merge",
                    ], "state": "WIRED"}

        token = self._resolve_token()
        if token is None:
            return {"ok": False, "not_connected": True, **plan,
                    "error": "GitHub not connected — no PAT in the "
                             "vault and no env token, so no branch "
                             "or PR was created. Steps setup_steps "
                             "me hain (Contents + Pull requests "
                             "write chahiye is lane ke liye)",
                    "setup_steps": list(WRITE_SETUP_STEPS)}
        for path, blob in normalised:
            if token.encode() in blob:
                self._audit("open_draft_pr_refused", branch,
                            f"token in file {path}", status="refused")
                return {"ok": False, "error": f"file {path!r} "
                        "contains the GitHub token itself — refused, "
                        "nothing sent"}
        clean_title = _scrub(title, token).strip()[:_MAX_TITLE] \
            or f"selffix: {fp}"
        clean_body = _scrub(body, token).strip()[:_MAX_BODY]
        pr_body = (clean_body + "\n\n" if clean_body else "") + (
            f"Sentinel S1 self-fix draft — fingerprint `{fp}`, "
            f"branch `{branch}`.\n"
            "Draft hai: merge sirf Teji karega, per PR. "
            "Sentinel khud merge nahi karta.")
        message = _scrub(commit_message, token).strip()[:200] \
            or f"selffix({fp}): {clean_title}"[:200]
        api = f"{API_BASE}/repos/{owner_name}/{repo_name}"

        def fail(err):
            self._audit("open_draft_pr_stopped", branch,
                        f"stage={err.get('stage')} "
                        f"status={err.get('status')}",
                        status="stopped")
            return {**err, **plan}

        # 1. Already an open PR for this fingerprint? Return it.
        pr, err = self._existing_pr(token, api, owner_name, branch)
        if err:
            return fail(err)
        if pr is not None:
            self._audit("open_draft_pr_existing", branch,
                        f"pr={pr.get('number')}")
            return {**self._pr_result(pr, branch, repo_full, base,
                                      fp, already=True),
                    "files": paths}

        # 2. Base branch sha + tree.
        data, err = self._call(
            token, "GET",
            f"{api}/branches/{quote(base, safe='/')}", None,
            "get_base_branch", expect=(200,))
        if err:
            return fail(err)
        commit_obj = data.get("commit") if isinstance(data, dict) \
            else None
        base_sha = (commit_obj or {}).get("sha")
        base_tree = ((commit_obj or {}).get("commit") or {}) \
            .get("tree", {}).get("sha")
        if not base_sha or not base_tree:
            return fail({"ok": False, "stopped": True,
                         "stage": "get_base_branch",
                         "error": "GitHub returned an unexpected "
                                  "answer for the base branch"})

        # 3. Branch: create at base, reuse if still at base, fail
        #    closed if it diverged with no PR (a human must look).
        data, err = self._call(
            token, "GET", f"{api}/git/ref/heads/{branch}", None,
            "check_branch", expect=(200, 404))
        if err:
            return fail(err)
        existing_sha = None
        if isinstance(data, dict):
            existing_sha = (data.get("object") or {}).get("sha")
        if existing_sha is None:
            _, err = self._call(
                token, "POST", f"{api}/git/refs",
                {"ref": f"refs/heads/{branch}", "sha": base_sha},
                "create_branch", expect=(201,))
            if err:
                return fail(err)
        elif existing_sha != base_sha:
            return fail({"ok": False, "stopped": True,
                         "stage": "check_branch",
                         "error": f"branch {branch} already exists "
                                  "with other commits and no open "
                                  "PR — fail closed, Teji dekhega; "
                                  "kuch overwrite nahi kiya"})

        # 4. Blobs -> tree -> commit -> ref (force=False).
        tree_entries = []
        for path, blob in normalised:
            data, err = self._call(
                token, "POST", f"{api}/git/blobs",
                {"content": base64.b64encode(blob).decode("ascii"),
                 "encoding": "base64"},
                "create_blob", expect=(201,))
            if err:
                return fail(err)
            if not isinstance(data, dict) or not data.get("sha"):
                return fail({"ok": False, "stopped": True,
                             "stage": "create_blob",
                             "error": "GitHub returned no blob sha"})
            tree_entries.append({"path": path, "mode": "100644",
                                 "type": "blob", "sha": data["sha"]})
        data, err = self._call(
            token, "POST", f"{api}/git/trees",
            {"base_tree": base_tree, "tree": tree_entries},
            "create_tree", expect=(201,))
        if err:
            return fail(err)
        tree_sha = data.get("sha") if isinstance(data, dict) else None
        if not tree_sha:
            return fail({"ok": False, "stopped": True,
                         "stage": "create_tree",
                         "error": "GitHub returned no tree sha"})
        data, err = self._call(
            token, "POST", f"{api}/git/commits",
            {"message": message, "tree": tree_sha,
             "parents": [base_sha]},
            "create_commit", expect=(201,))
        if err:
            return fail(err)
        commit_sha = data.get("sha") if isinstance(data, dict) else None
        if not commit_sha:
            return fail({"ok": False, "stopped": True,
                         "stage": "create_commit",
                         "error": "GitHub returned no commit sha"})
        _, err = self._call(
            token, "PATCH", f"{api}/git/refs/heads/{branch}",
            {"sha": commit_sha, "force": False},
            "update_branch", expect=(200,))
        if err:
            return fail(err)

        # 5. DRAFT PR. draft=True is hardcoded — no parameter can
        #    turn it off, and there is no merge call after this.
        data, err = self._call(
            token, "POST", f"{api}/pulls",
            {"title": clean_title, "body": pr_body, "head": branch,
             "base": base, "draft": True},
            "create_pr", expect=(201,))
        if err:
            if err.get("status") == 422:
                pr, pr_err = self._existing_pr(
                    token, api, owner_name, branch)
                if pr_err is None and pr is not None:
                    self._audit("open_draft_pr_existing", branch,
                                f"pr={pr.get('number')} after 422")
                    return {**self._pr_result(
                        pr, branch, repo_full, base, fp,
                        already=True), "files": paths,
                        "commit_sha": commit_sha}
            return fail(err)
        if not isinstance(data, dict) or not data.get("number"):
            return fail({"ok": False, "stopped": True,
                         "stage": "create_pr",
                         "error": "GitHub returned an unexpected "
                                  "answer for the pull request",
                         "commit_sha": commit_sha})
        if data.get("draft") is not True:
            self._audit("open_draft_pr_not_draft", branch,
                        f"pr={data.get('number')}", status="alert")
            return {"ok": False, "draft_not_confirmed": True,
                    "stopped": True, **plan,
                    "pr_number": data.get("number"),
                    "pr_url": str(data.get("html_url", "")),
                    "commit_sha": commit_sha,
                    "error": "PR ban gaya lekin GitHub ne draft "
                             "confirm nahi kiya — Teji GitHub par "
                             "check kare; merge phir bhi nahi hua"}
        self._audit("open_draft_pr", branch,
                    f"repo={repo_full} pr={data['number']} "
                    f"files={len(paths)} draft=true")
        return {**self._pr_result(data, branch, repo_full, base, fp,
                                  already=False),
                "files": paths, "commit_sha": commit_sha}
