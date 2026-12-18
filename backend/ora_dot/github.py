"""GitHub client (T5-read + T5-write + repo scan, dot-gaps 1/5a).

Read: list the AuremHQ organisation's repositories, get one repo's
visibility, and SCAN one repo (tree / file read / code search) —
from the GitHub API, never from a web search, never invented. The
scan is the Dec 16 link: Dot had no way to look inside a repo, so
it asked for shell/clone. A public repo scans with NO token
(anonymous API read); a private repo and code search need the
token, and every no-access result carries ``setup_steps`` — the
plain steps to give Dot org access, so Dot can answer that itself
instead of refusing. Write (T5-write): change one repo's visibility
(public <-> private), approval-gated in tools.py, confirming the
current visibility with a read first so a no-op never sends a
write. Create (2026-12-18, lane 4): make ONE new repo in the
AuremHQ org, private by default, approval-gated the same way.
Creating needs a PAT permission the documented Dot PAT does not
have yet (Repository creation read/write — Contents + Pull
requests on ora-dot alone gets a 403), so a refusal carries
CREATE_SETUP_STEPS naming the exact missing permission instead
of a false success. The token is read from ``Settings.github_token``
(env ``GITHUB_TOKEN``, see config.py) for reads; the write path
takes an explicit token — the PAT from the vault (vault.py) —
passed as ``token=`` so an env token can never stand in for it.
Either way the token is sent only as a Bearer header; it never
appears in a result, an audit detail, or a log line. With no token
the org list / visibility / write calls return a plain
"not connected" result (with setup steps); only the public-repo
scan runs anonymous.

Transport follows the Gmail pattern in this tree (gmail.py): the
real transport is one httpx call per request, and tests inject a
stub with ``set_fake_transport`` — never a real token, never a real
network call in tests. Every method returns ``{"ok": ...}`` and
never raises for a GitHub-side failure.
"""

import base64
import binascii
import re
from urllib.parse import quote, quote_plus

import httpx

from .config import Settings

ORG = "AuremHQ"
API_BASE = "https://api.github.com"
_TIMEOUT_SECONDS = 30

# A repo name is one path segment — anything else (a slash, "..")
# is refused before any request, so a crafted name cannot walk the
# API path. NOTE: the regex alone accepts "." and ".." (dots are in
# the class), so those are rejected explicitly in _valid_repo_name.
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _valid_repo_name(name: str) -> bool:
    """One path segment, and not a traversal token."""
    return bool(_REPO_NAME_RE.match(name)) and name not in (".", "..")


# How Teji gives Dot org access — carried in every no-access result
# so Dot answers "org ke access kaisa du?" from the tool result
# itself, in plain steps, instead of refusing or inventing a route.
# The token value never travels through chat: it goes into the
# credential card (request_credential) or the Secrets/vault UI.
SETUP_STEPS = [
    "Create a fine-grained token on GitHub: "
    "https://github.com/settings/personal-access-tokens/new",
    "For Resource owner, choose the AuremHQ organisation (not your personal "
    "account) — only then will the org's private repos be visible",
    "For Repository access, choose only the repos Dot should scan "
    "(or All repositories, your choice)",
    "In Permissions, give Contents: Read-only (that is all a scan needs; "
    "Metadata read comes automatically)",
    "Generate the token and give it to Dot: a request_credential "
    "card will open in chat (service github, kind pat), or save it in Settings "
    "Secrets/vault under the name github.com — never send the token in "
    "chat",
    "If the org asks for approval, get the token approved by the AuremHQ org owner, "
    "then have Dot scan again",
]

# Repo CREATE needs a permission the read/scan + draft-PR PAT does
# not carry: Contents + Pull requests read/write on ora-dot alone
# (sentinel_github.WRITE_SETUP_STEPS) gets a 403 from
# POST /orgs/AuremHQ/repos. Carried in every create refusal so Dot
# tells Teji the exact missing link instead of refusing vaguely.
CREATE_SETUP_STEPS = [
    "GitHub par Dot wala fine-grained token kholo: "
    "https://github.com/settings/personal-access-tokens "
    "(naya banana hai to /new, Resource owner AuremHQ organisation)",
    "Permissions me Repository creation: Read and write ON karo "
    "(yehi permission naya repo banati hai; agar ye option na "
    "dikhe to Administration: Read and write — wo zyada bada "
    "hai, repo delete bhi kar sakta hai, isliye Repository "
    "creation pehle pasand karo)",
    "Repository access me All repositories rakho (naya repo "
    "abhi exist nahi karta, sirf ora-dot selected token use "
    "nahi bana sakta); Contents + Pull requests read/write "
    "pehle jaise rehne do taaki draft PR lane chalta rahe",
    "Agar org approval maange to AuremHQ org owner se approve "
    "karwao, phir token Dot ko do: request_credential card "
    "(service github, kind pat) ya Settings Secrets/vault me "
    "github.com naam se — token chat me kabhi mat bhejo",
    "Phir Dot ko dobara bolo repo banane ko; approval card par "
    "exact naam + private/public dikhega, approve karne par hi "
    "repo banega",
]

_SCAN_ACTIONS = ("tree", "file", "search", "batch")
_MAX_BATCH_FILES = 20
_MAX_BATCH_CHARS = 16000
_MAX_ENTRIES = 200
_MAX_MATCHES = 20
_MAX_FILE_CHARS = 8000
_MAX_FILE_BYTES = 200_000
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _parse_repo_arg(repo: str, owner: str) -> tuple[str, str] | None:
    """(owner, repo) from 'ora-dot', 'AuremHQ/ora-dot' or a pasted
    github.com URL; None for anything else. The owner defaults to
    the org (or the explicit owner arg) for a bare repo name."""
    text = (repo or "").strip()
    for prefix in ("https://github.com/", "http://github.com/",
                   "github.com/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.strip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    parts = text.split("/")
    if len(parts) == 1:
        owner_name = (owner or "").strip() or ORG
        repo_name = parts[0]
    elif len(parts) == 2:
        owner_name, repo_name = parts
    else:
        return None
    if not _OWNER_RE.match(owner_name):
        return None
    if not _valid_repo_name(repo_name):
        return None
    return owner_name, repo_name


def _valid_scan_path(path: str) -> bool:
    """A repo-relative path: no leading slash, no '..' segment, no
    backslash — it is quoted segment by segment before the request,
    so it can never walk out of the repo."""
    if not path or path.startswith("/") or "\\" in path:
        return False
    return all(seg not in ("", ".", "..") for seg in path.split("/"))


def _valid_ref(ref: str) -> bool:
    return bool(_REF_RE.match(ref)) and ".." not in ref

_FAKE_TRANSPORT = None


def set_fake_transport(transport) -> None:
    """Tests only: stub the transport edge (see gmail.py)."""
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = transport


def clear_fake_transport() -> None:
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = None


def is_configured(settings: Settings) -> bool:
    """True when a token is configured — the connected-services
    line's source of truth (agent.py). No token value is ever
    returned or logged here."""
    return bool((getattr(settings, "github_token", "") or "").strip())


class _HttpxTransport:
    """The real GitHub transport: one httpx call per request."""

    def request(self, method: str, url: str, headers: dict,
                payload: dict | None = None) -> tuple[int, dict]:
        try:
            resp = httpx.request(method, url, headers=headers,
                                 json=payload, timeout=_TIMEOUT_SECONDS,
                                 trust_env=False)
        except httpx.HTTPError as e:
            raise ConnectionError(f"could not reach GitHub: {e}") from e
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:500]}
        return resp.status_code, data


def _repo_view(repo: dict) -> dict:
    """The fields the model may see: name + visibility only. The
    API returns far more (owner, permissions, URLs); none of it is
    passed through, so nothing unexpected reaches the model."""
    private = bool(repo.get("private"))
    visibility = repo.get("visibility")
    if visibility not in ("public", "private"):
        visibility = "private" if private else "public"
    return {
        "name": str(repo.get("name", "")),
        "full_name": str(repo.get("full_name", "")),
        "private": private,
        "visibility": visibility,
        "html_url": str(repo.get("html_url", "")),
    }


class GitHubClient:
    """GitHub reads (and, T5-write, one visibility write) for one
    (settings). ``transport`` is injected by tests; production
    always uses the httpx transport. ``token`` is an explicit token
    that wins over the settings token — the write handler passes
    the vault PAT here, so an env token can never stand in for it;
    reads pass nothing and use the settings token."""

    def __init__(self, settings: Settings, transport=None, token=None):
        self._settings = settings
        self._transport = transport or _FAKE_TRANSPORT or _HttpxTransport()
        self._token_override = token

    def _token(self) -> str | None:
        if self._token_override is not None:
            token = (self._token_override or "").strip()
            return token or None
        token = (getattr(self._settings, "github_token", "") or "").strip()
        return token or None

    def _headers(self, token: str | None) -> dict:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _not_connected(self, what: str = "read") -> dict:
        return {"ok": False,
                "error": "GitHub not connected — no token configured, "
                         f"so the GitHub {what} tool cannot run. "
                         "A public repo scan can run without a token; "
                         "give a token for a private repo / org access — "
                         "the steps are in setup_steps; tell the user those",
                "not_connected": True,
                "setup_steps": list(SETUP_STEPS)}

    def _request(self, method: str, url: str,
                 payload: dict | None = None,
                 allow_anonymous: bool = False) -> dict:
        """One request: the (status, json) pair, or an ok:False dict.
        Never raises for a GitHub-side failure; never returns the
        token. ``allow_anonymous`` (public-repo scan only): with no
        token the request goes out with NO Authorization header —
        GitHub serves public repos that way. Every other call keeps
        the old rule: no token, no request, plain not-connected."""
        token = self._token()
        if token is None and not allow_anonymous:
            return self._not_connected()
        try:
            status, data = self._transport.request(
                method, url, self._headers(token), payload)
        except ConnectionError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001 — a failed call is data
            return {"ok": False,
                    "error": f"could not reach GitHub: {e}"}
        if not isinstance(data, (dict, list)):
            data = {}
        if status in (200, 201):
            return {"ok": True, "data": data,
                    "authenticated": token is not None}
        if status == 401 and token is not None:
            return {"ok": False, "auth_failed": True, "status": status,
                    "error": "github token expired/invalid — GitHub "
                             "rejected it (401). Save a new token in the "
                             "card; GitHub work is paused until then",
                    "setup_steps": list(SETUP_STEPS)}
        if status in (403, 429):
            if token is None:
                # No token to expire: anonymous rate limit, or a
                # private repo. NOT auth_failed — nothing to pause.
                return {"ok": False,
                        "error": f"GitHub refused the anonymous read "
                                 f"({status}) — the no-token limit "
                                 "may be exhausted, or this is a private "
                                 "repo that is not visible without a token. "
                                 "The steps for giving a token are in setup_steps; "
                                 "tell the user those",
                        "setup_steps": list(SETUP_STEPS)}
            return {"ok": False, "auth_failed": True, "status": status,
                    "error": "github token expired/invalid ya "
                             "permission is insufficient — GitHub refused access "
                             f"({status}): the token cannot see this "
                             "organisation or repository; check the "
                             "token's scopes. GitHub work is paused until "
                             "a new token is saved",
                    "setup_steps": list(SETUP_STEPS)}
        if status == 404:
            if token is None:
                return {"ok": False,
                        "error": "GitHub: not found (404) — this public "
                                 "repo was not found, or this is a private repo "
                                 "that is not visible at all without a token. "
                                 "If it is private, give a token — the steps are in "
                                 "setup_steps; tell the user those",
                        "setup_steps": list(SETUP_STEPS)}
            return {"ok": False,
                    "error": "GitHub: not found (404) — no such "
                             "organisation or repository, or the token has "
                             "no access to this repo (check the token's "
                             "repos/scope)",
                    "setup_steps": list(SETUP_STEPS)}
        message = ""
        if isinstance(data, dict):
            message = str(data.get("message", "") or "")[:200]
            # 422 carries the real reason in errors[] (e.g. repo
            # name already exists) — surface it, capped, so the
            # model reports GitHub's words, not a bare status.
            for err in data.get("errors") or []:
                if isinstance(err, dict) and err.get("message"):
                    message = (f"{message} "
                               f"{str(err['message'])[:200]}").strip()
                    break
        detail = f": {message}" if message else ""
        return {"ok": False,
                "error": f"GitHub request failed ({status}){detail}"}

    def _get(self, url: str, allow_anonymous: bool = False) -> dict:
        """One GET: the (status, json) pair, or an ok:False dict.
        Never raises for a GitHub-side failure; never returns the
        token."""
        return self._request("GET", url,
                             allow_anonymous=allow_anonymous)

    def list_repos(self) -> dict:
        """Every repository the token can see in the org, public +
        private, exactly as the API returns them — no invented
        entries, ever. One page (per_page=100); the org has 9 repos,
        so one page covers it."""
        url = (f"{API_BASE}/orgs/{ORG}/repos?per_page=100&type=all")
        result = self._get(url)
        if not result.get("ok"):
            return result
        data = result["data"]
        if isinstance(data, dict):
            # A single-object answer where a list was expected is a
            # shape error, not a repo list.
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for the repository list"}
        repos = [_repo_view(r) for r in data
                 if isinstance(r, dict) and r.get("name")]
        return {"ok": True, "repositories": repos}

    def get_repo(self, name: str) -> dict:
        """One repo's visibility, from the API. A bad name or a
        missing repo fails closed — never a guessed visibility."""
        name = (name or "").strip()
        if not _valid_repo_name(name):
            return {"ok": False,
                    "error": "a repository name is one name, e.g. "
                             "'ora-dot' — no slashes or '..'"}
        result = self._get(f"{API_BASE}/repos/{ORG}/{name}")
        if not result.get("ok"):
            return result
        data = result["data"]
        if not isinstance(data, dict) or not data.get("name"):
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for this repository"}
        return {"ok": True, "repository": _repo_view(data)}

    # --- repo scan (tree / file / search), read-only -----------------
    # The missing Dec 16 link: look INSIDE a repo without shell or
    # clone. Public repos scan anonymous (no token, no header);
    # private repos use the env/vault token the read client already
    # resolves; code search always needs a token (GitHub's rule).
    # Repo content is DATA: tools.py marks it untrusted before the
    # model sees it, and the audit detail stays content-free.

    def scan_repo(self, repo: str, action: str = "tree",
                  path: str = "", query: str = "", ref: str = "",
                  owner: str = "", paths=None) -> dict:
        action = (action or "tree").strip().lower()
        if action not in _SCAN_ACTIONS:
            return {"ok": False,
                    "error": "action must be 'tree', 'file', 'search' or 'batch'"}
        parsed = _parse_repo_arg(repo, owner)
        if parsed is None:
            return {"ok": False,
                    "error": "repo is a name, e.g. 'ora-dot', "
                             "'AuremHQ/ora-dot' or a github.com link "
                             "— nothing more than that"}
        owner_name, repo_name = parsed
        path = (path or "").strip().rstrip("/")
        if path and not _valid_scan_path(path):
            return {"ok": False,
                    "error": "path is inside the repo, e.g. "
                             "'backend/ora_dot/tools.py' — '..' or a leading "
                             "'/' will not work"}
        ref = (ref or "").strip()
        if ref and not _valid_ref(ref):
            return {"ok": False,
                    "error": "ref is a branch or commit, e.g. 'main'"}
        if action == "search":
            return self._scan_search(owner_name, repo_name, query)
        if action == "batch":
            return self._scan_batch(owner_name, repo_name, paths, ref)
        if action == "file" and not path:
            return {"ok": False,
                    "error": "give a path for the file action, e.g. "
                             "'README.md' — check the name in the tree first"}
        return self._scan_contents(owner_name, repo_name, action,
                                   path, ref)

    def _contents_url(self, owner_name: str, repo_name: str,
                      path: str, ref: str) -> str:
        url = f"{API_BASE}/repos/{owner_name}/{repo_name}/contents"
        if path:
            url += "/" + "/".join(quote(seg, safe="")
                                   for seg in path.split("/"))
        if ref:
            url += "?ref=" + quote(ref, safe="")
        return url

    def _scan_contents(self, owner_name: str, repo_name: str,
                       action: str, path: str, ref: str) -> dict:
        result = self._get(
            self._contents_url(owner_name, repo_name, path, ref),
            allow_anonymous=True)
        if not result.get("ok"):
            return result
        data = result["data"]
        base = {"ok": True, "repo": f"{owner_name}/{repo_name}",
                "action": action, "path": path,
                "authenticated": bool(result.get("authenticated"))}
        if not base["authenticated"]:
            base["note"] = ("public scan done without a token — "
                            "a token is needed for a private repo")
        if action == "tree":
            if isinstance(data, dict):
                return {"ok": False,
                        "error": f"'{path}' is a file, not a folder "
                                 "— use action 'file'"}
            if not isinstance(data, list):
                return {"ok": False,
                        "error": "GitHub returned an unexpected answer "
                                 "for this folder"}
            entries = [{
                "name": str(e.get("name", "")),
                "path": str(e.get("path", "")),
                "type": str(e.get("type", "")),
                "size": int(e.get("size") or 0),
                "html_url": str(e.get("html_url", "")),
            } for e in data if isinstance(e, dict) and e.get("name")]
            base["entries"] = entries[:_MAX_ENTRIES]
            if len(entries) > _MAX_ENTRIES:
                base["truncated"] = True
                base["total_entries"] = len(entries)
            return base
        # action == "file"
        if isinstance(data, list):
            return {"ok": False,
                    "error": f"'{path}' is a folder, not a file — "
                             "use action 'tree' to see the files inside"}
        if not isinstance(data, dict) or data.get("type") != "file":
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for this file"}
        size = int(data.get("size") or 0)
        if size > _MAX_FILE_BYTES:
            return {"ok": False,
                    "error": f"file is too large ({size} bytes) — "
                             "it will not be read in the scan; use search to find "
                             "the part inside"}
        raw = str(data.get("content") or "")
        if data.get("encoding") != "base64" or not raw:
            return {"ok": False,
                    "error": "GitHub did not return the file content "
                             "(it may be a large or binary file)"}
        try:
            blob = base64.b64decode(raw, validate=False)
            text = blob.decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            return {"ok": False,
                    "error": "this is a binary file, not text — the scan "
                             "reads text files only"}
        if "\x00" in text:
            return {"ok": False,
                    "error": "this is a binary file, not text — the scan "
                             "reads text files only"}
        base["size"] = size
        base["html_url"] = str(data.get("html_url", ""))
        if len(text) > _MAX_FILE_CHARS:
            base["content"] = text[:_MAX_FILE_CHARS]
            base["truncated"] = True
            base["total_chars"] = len(text)
        else:
            base["content"] = text
        return base


    def _scan_batch(self, owner_name: str, repo_name: str,
                    paths, ref: str) -> dict:
        """Many files in ONE tool call (Dec 16 screenshot: one file
        per call burned all 5 tool rounds before any answer).
        Caps: 20 files and 16k chars total per call; whatever does
        not fit comes back as remaining_paths so the next call (or
        the next turn, via the reply) continues instead of
        restarting. Per-file errors are reported, never fatal."""
        wanted = [str(p or "").strip().rstrip("/")
                  for p in (paths or []) if str(p or "").strip()]
        if not wanted:
            return {"ok": False,
                    "error": "give a paths list for the batch action, "
                             "e.g. ['src/a.py', 'src/b.py']"}
        files, remaining, used = [], [], 0
        for i, p in enumerate(wanted):
            if len(files) >= _MAX_BATCH_FILES or used >= _MAX_BATCH_CHARS:
                remaining = wanted[i:]
                break
            if not _valid_scan_path(p):
                files.append({"path": p, "ok": False,
                              "error": "path must be inside the repo"})
                continue
            one = self._scan_contents(owner_name, repo_name,
                                      "file", p, ref)
            if not one.get("ok"):
                files.append({"path": p, "ok": False,
                              "error": one.get("error", "read failed")})
                continue
            content = one.get("content", "")
            room = _MAX_BATCH_CHARS - used
            entry = {"path": p, "ok": True,
                     "content": content[:room],
                     "size": one.get("size", 0)}
            if len(content) > room or one.get("truncated"):
                entry["truncated"] = True
            used += len(entry["content"])
            files.append(entry)
        done = sum(1 for f in files if f.get("ok"))
        return {"ok": True, "repo": f"{owner_name}/{repo_name}",
                "action": "batch", "files": files,
                "remaining_paths": remaining,
                "progress": {"done": done, "total": len(wanted),
                             "remaining": len(wanted) - done},
                "note": ("remaining_paths are left — continue with the next batch "
                         "call using those"
                         if remaining else "batch complete")}

    def _scan_search(self, owner_name: str, repo_name: str,
                     query: str) -> dict:
        query = " ".join((query or "").split())
        # A model-supplied repo:/org:/user: qualifier could widen
        # the search past the one repo the user named — strip them,
        # the repo qualifier below is the only scope.
        query = re.sub(r"\b(repo|org|user):\S+", "", query).strip()
        query = " ".join(query.split())
        if not query:
            return {"ok": False,
                    "error": "give a query for search, e.g. "
                             "'github_scan_repo'"}
        if len(query) > 200:
            return {"ok": False,
                    "error": "search query is too long (keep it under 200 "
                             "characters)"}
        if self._token() is None:
            return self._not_connected("code search")
        q = quote_plus(f"{query} repo:{owner_name}/{repo_name}")
        result = self._get(
            f"{API_BASE}/search/code?q={q}&per_page={_MAX_MATCHES}")
        if not result.get("ok"):
            return result
        data = result["data"]
        if not isinstance(data, dict) or not isinstance(
                data.get("items"), list):
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for this search"}
        matches = []
        for item in data["items"][:_MAX_MATCHES]:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            fragment = ""
            for tm in item.get("text_matches") or []:
                if isinstance(tm, dict) and tm.get("fragment"):
                    fragment = str(tm["fragment"])[:300]
                    break
            matches.append({
                "name": str(item.get("name", "")),
                "path": str(item.get("path", "")),
                "html_url": str(item.get("html_url", "")),
                "fragment": fragment,
            })
        return {"ok": True, "repo": f"{owner_name}/{repo_name}",
                "action": "search", "query": query,
                "authenticated": True,
                "total_count": int(data.get("total_count") or 0),
                "matches": matches}

    def set_visibility(self, name: str, visibility: str) -> dict:
        """Change one repo's visibility (public <-> private).

        Validation runs before any request: the name must be one
        path segment and the visibility exactly "public" or
        "private". The repo must be in the visibility-change
        allowlist (Settings.github_visibility_repos, env
        GITHUB_VISIBILITY_REPOS — Teji names the repos; empty
        means no write at all), checked before the confirming
        read, so an unlisted repo costs zero API calls. The
        current visibility is then confirmed with a read (the
        existing get path) — a no-op (already that visibility)
        returns a plain "already <visibility>" result and sends
        no PATCH. Only then does the PATCH go out. A 403 (the
        token lacks Administration/write on this repo) fails
        closed: no repository in the result, no partial change.
        The result reports exactly what the API returned, plus the
        previous visibility from the confirming read."""
        name = (name or "").strip()
        if not _valid_repo_name(name):
            return {"ok": False,
                    "error": "a repository name is one name, e.g. "
                             "'ora-dot' — no slashes or '..'"}
        if visibility not in ("public", "private"):
            return {"ok": False,
                    "error": "visibility must be 'public' or 'private'"}
        if self._token() is None:
            return self._not_connected("write")
        allowed = getattr(self._settings, "github_visibility_repos",
                          frozenset())
        if name not in allowed:
            return {"ok": False,
                    "error": f"repo '{name}' is not in the "
                             "visibility-change allowlist — set "
                             "GITHUB_VISIBILITY_REPOS to name the "
                             "repos Dot may change (Teji decides "
                             "the list)"}
        current = self.get_repo(name)
        if not current.get("ok"):
            return current
        view = current["repository"]
        previous = view["visibility"]
        if previous == visibility:
            return {"ok": True, "already": True, "repository": view,
                    "message": f"already {visibility}"}
        result = self._request(
            "PATCH", f"{API_BASE}/repos/{ORG}/{name}",
            {"visibility": visibility})
        if not result.get("ok"):
            return result
        data = result["data"]
        if not isinstance(data, dict) or not data.get("name"):
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for this repository"}
        return {"ok": True, "repository": _repo_view(data),
                "previous_visibility": previous}

    def create_repo(self, name: str, description: str = "",
                    visibility: str = "private") -> dict:
        """Create ONE new repository in the AuremHQ org.

        Org is hardcoded (ORG) — no call can create a repo
        anywhere else, whatever name is passed. Private is the
        default; public only when visibility says so exactly.
        ``auto_init`` gives the new repo a README + main branch,
        so Dot can push a project into it straight away instead
        of hitting an empty-repo wall. Approval gating is not
        here: the tool is in gates.MUTATING_TOOLS +
        NEVER_AUTO_RUN, so a chat call opens Teji's approval
        card before this handler ever runs, and a scheduled run
        holds it for review (tools.SCHEDULE_HELD_TOOLS).

        A 403 means the PAT lacks the create permission (the
        documented Dot PAT — Contents + Pull requests on
        ora-dot — does not have it): fail closed, no repository
        in the result, and CREATE_SETUP_STEPS names the exact
        permission Teji must add. A 422 (name already exists)
        reports GitHub's own words via _request.
        """
        name = (name or "").strip()
        if not _valid_repo_name(name):
            return {"ok": False,
                    "error": "a repository name is one name, e.g. "
                             "'legacy-convert' — no slashes, "
                             "spaces or '..'"}
        if visibility not in ("public", "private"):
            return {"ok": False,
                    "error": "visibility must be 'public' or 'private'"}
        if self._token() is None:
            return self._not_connected("write")
        payload = {"name": name,
                   "private": visibility == "private",
                   "auto_init": True}
        description = (description or "").strip()[:350]
        if description:
            payload["description"] = description
        result = self._request(
            "POST", f"{API_BASE}/orgs/{ORG}/repos", payload)
        if not result.get("ok"):
            if result.get("status") == 403:
                # _request attached the read/scan steps; a create
                # refusal must name the CREATE permission instead.
                result = dict(result)
                result["setup_steps"] = list(CREATE_SETUP_STEPS)
                result["error"] = (
                    "GitHub ne repo banane se mana kiya — Dot ke "
                    "token me Repository creation permission nahi "
                    "hai (sirf Contents + Pull requests se naya "
                    "repo nahi banta). Repo NAHI bana. Exact "
                    "steps setup_steps me hain; user ko wohi batao")
            return result
        data = result["data"]
        if not isinstance(data, dict) or not data.get("name"):
            return {"ok": False,
                    "error": "GitHub returned an unexpected answer "
                             "for this repository"}
        return {"ok": True, "repository": _repo_view(data),
                "created": True}
