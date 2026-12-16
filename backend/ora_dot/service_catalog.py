"""CV-5: the service catalog.

One entry per service the credential card knows: an id, a display name,
a hint (what token to make), the vault site its credential is saved
under, the usual kind, and a ``ping`` — a function ``token -> status``
that tests the token against the service's own API. An unknown service
is the ``custom`` entry: a generic hint, saved untested.

Adding a service is a catalog entry (``register``) — no tool code, no
change to the card or the save route. The ping URL is fixed here, in
code: it never comes from a request, so a token cannot be steered to
another host.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from .http_ping import ping_get

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    hint: str
    site: str
    kind: str                       # pat | token | api_key
    ping: Callable[[str], str] | None = None


def _get(url: str) -> Callable[[str], str]:
    return lambda token: ping_get(url, token)


CATALOG: dict[str, Service] = {}


def register(service: Service) -> None:
    if not _ID_RE.match(service.id or ""):
        raise ValueError("service id must be a short lowercase name")
    if service.id in CATALOG:
        raise ValueError(f"service {service.id!r} is already in the catalog")
    if not service.site or not service.name.strip() or not service.hint.strip():
        raise ValueError("a service needs a site, a name and a hint")
    CATALOG[service.id] = service


def unregister(service_id: str) -> None:
    if service_id not in _BUILTIN:
        CATALOG.pop(service_id, None)


for _svc in (
    Service("github", "GitHub",
            "Make a fine-grained token on GitHub for the organisation, "
            "read-only: Contents, Metadata and Pull requests set to Read, "
            "only the repositories Dot needs.",
            "github.com", "pat", _get("https://api.github.com/user")),
    Service("gmail", "Gmail",
            "A Google access token that can read mail (gmail.readonly). "
            "Prefer the Connect Gmail button in Connectors; paste a token "
            "here only if you made one yourself.",
            "gmail.com", "token",
            _get("https://gmail.googleapis.com/gmail/v1/users/me/profile")),
    Service("calendar", "Google Calendar",
            "A Google access token for Calendar (calendar.readonly).",
            "calendar.google.com", "token",
            _get("https://www.googleapis.com/calendar/v3/users/me/"
                 "calendarList?maxResults=1")),
    Service("openai", "OpenAI / LLM",
            "An API key from your OpenAI (or compatible) account. Use a "
            "key with a spending limit, not your main one.",
            "openai.com", "api_key", _get("https://api.openai.com/v1/models")),
    Service("custom", "Other service",
            "Paste the token or key exactly as the service gave it. Dot "
            "cannot test it automatically; it is saved encrypted on this PC.",
            "", "token", None),
):
    CATALOG[_svc.id] = _svc
_BUILTIN = frozenset(CATALOG)


def lookup(raw) -> Service:
    """The catalog entry for a service id or vault site; anything
    unknown (or not text) is ``custom``."""
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key:
            for svc in CATALOG.values():
                if svc.id != "custom" and key in (svc.id, svc.site):
                    return svc
    return CATALOG["custom"]


def site_for(platform: str) -> str | None:
    """The vault site for a catalog service id ("calendar" ->
    "calendar.google.com"), or None when it is not a known id."""
    key = (platform or "").strip().lower()
    svc = CATALOG.get(key)
    return svc.site if svc is not None and svc.id != "custom" else None


def public_list() -> list[dict]:
    """What the card needs. No ping, no URL."""
    return [{"id": s.id, "name": s.name, "hint": s.hint, "kind": s.kind,
             "testable": s.ping is not None} for s in CATALOG.values()]
