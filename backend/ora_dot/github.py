"""GitHub client (T5-read + T5-write, dot-gaps gaps 1 and 5a).

Read: list the AuremHQ organisation's repositories and get one
repo's visibility, from the GitHub API — never from a web search,
never invented. Write (T5-write): change one repo's visibility
(public <-> private), approval-gated in tools.py, confirming the
current visibility with a read first so a no-op never sends a
write. The token is read from ``Settings.github_token``
(env ``GITHUB_TOKEN``, see config.py) for reads; the write path
takes an explicit token — the PAT from the vault (vault.py) —
passed as ``token=`` so an env token can never stand in for it.
Either way the token is sent only as a Bearer header; it never
appears in a result, an audit detail, or a log line. The token
does not exist yet — Teji creates a fine-grained PAT later and
provides it when the write tool is ready to test; until then
every call returns a plain "not connected" result.

Transport follows the Gmail pattern in this tree (gmail.py): the
real transport is one httpx call per request, and tests inject a
stub with ``set_fake_transport`` — never a real token, never a real
network call in tests. Every method returns ``{"ok": ...}`` and
never raises for a GitHub-side failure.
"""

import re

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

    def _headers(self, token: str) -> dict:
        return {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
        }

    def _not_connected(self, what: str = "read") -> dict:
        return {"ok": False,
                "error": "GitHub not connected — no token configured, "
                         f"so the GitHub {what} tool cannot run",
                "not_connected": True}

    def _request(self, method: str, url: str,
                 payload: dict | None = None) -> dict:
        """One request: the (status, json) pair, or an ok:False dict.
        Never raises for a GitHub-side failure; never returns the
        token."""
        token = self._token()
        if token is None:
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
        if status == 200:
            return {"ok": True, "data": data}
        if status == 401:
            return {"ok": False, "auth_failed": True,
                    "error": "github token expire/invalid hai — GitHub "
                             "rejected it (401). Save a new token in the "
                             "card; GitHub work is paused until then"}
        if status == 403:
            return {"ok": False, "auth_failed": True,
                    "error": "github token expire/invalid hai ya "
                             "permission kam hai — GitHub refused access "
                             "(403): the token cannot see this "
                             "organisation or repository; check the "
                             "token's scopes. GitHub work is paused until "
                             "a new token is saved"}
        if status == 404:
            return {"ok": False,
                    "error": "GitHub: not found (404) — no such "
                             "organisation or repository"}
        message = str(data.get("message", "") or "")[:200]
        detail = f": {message}" if message else ""
        return {"ok": False,
                "error": f"GitHub request failed ({status}){detail}"}

    def _get(self, url: str) -> dict:
        """One GET: the (status, json) pair, or an ok:False dict.
        Never raises for a GitHub-side failure; never returns the
        token."""
        return self._request("GET", url)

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
