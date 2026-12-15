"""One approval per task (Phase 10).

The user approves one browser step and ticks "approve for this task":
the next *safe* clicks and fills of THE SAME run, on THE SAME site,
then run without a new card. Everything risky keeps its own card:

* a submit / pay / send / delete / confirm style element,
* an element Dot cannot read (unknown = ask),
* a fill that presses Enter, or uses a credential,
* a download, the shell, file writes and deletes (never grantable),
* any other run, any other site, anything after 15 minutes.

Grants live in memory only: a restart ends them. They never replace the
takeover hold, the wall, deny rules or the injection check — those run
before this is asked.
"""

from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlparse

TTL_S = 900
GRANTABLE = frozenset({"browser_click", "browser_fill"})

_SUBMIT = re.compile(
    r"\b(submit|pay|payment|buy|purchase|order|checkout|check out|send|"
    r"post|publish|delete|remove|erase|confirm|transfer|withdraw|"
    r"subscribe|donate|book|reserve|sign up|signup|register|apply|"
    r"accept|agree|upgrade|place|finish|complete|proceed|continue to)\b",
    re.IGNORECASE)

_LOCK = threading.Lock()
_GRANTS: dict[str, dict] = {}


def host_of(url: str | None) -> str:
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def grant(run_id: str | None, tool: str, host: str,
          now: float | None = None) -> bool:
    """Record a grant. Refused (False) for a tool that can never be
    granted, or without a run and a site."""
    if not run_id or not host or tool not in GRANTABLE:
        return False
    t = time.time() if now is None else now
    with _LOCK:
        _GRANTS[run_id] = {"host": host.lower(), "until": t + TTL_S}
    return True


def has(run_id: str | None, tool: str, host: str,
        now: float | None = None) -> bool:
    if not run_id or tool not in GRANTABLE:
        return False
    t = time.time() if now is None else now
    with _LOCK:
        g = _GRANTS.get(run_id)
        if g is None:
            return False
        if t > g["until"]:
            del _GRANTS[run_id]
            return False
        return g["host"] == (host or "").lower()


def end(run_id: str | None) -> None:
    if run_id:
        with _LOCK:
            _GRANTS.pop(run_id, None)


def is_submit_like(dom: dict | None) -> bool:
    """True when the element could send, pay, delete or confirm — and
    also when Dot cannot tell what it is (unknown = ask)."""
    if not dom:
        return True
    label = " ".join(str(dom.get(k) or "") for k in
                     ("text", "aria_label")).strip()
    if not label:
        return True
    return bool(_SUBMIT.search(label))


def allows(settings, run_id: str | None, tool: str, args: dict,
           now: float | None = None) -> bool:
    """May this call run on the run's standing task approval?"""
    if not run_id or tool not in GRANTABLE:
        return False
    args = args or {}
    if args.get("allow_credentials") or args.get("press_enter"):
        return False
    from . import browser
    page = browser.current_page(settings)
    host = host_of((page or {}).get("url"))
    if not host or not has(run_id, tool, host, now=now):
        return False
    dom = browser.describe_element(settings,
                                   str(args.get("selector", "")))
    if dom is None or host_of(dom.get("url")) != host:
        return False
    return not is_submit_like(dom)


def for_approval(settings, tool: str, args: dict) -> str | None:
    """The site to bind a new grant to, taken BEFORE the approved
    action runs; None when this action may not start a grant."""
    if tool not in GRANTABLE:
        return None
    args = args or {}
    if args.get("allow_credentials") or args.get("press_enter"):
        return None
    from . import browser
    page = browser.current_page(settings)
    host = host_of((page or {}).get("url"))
    if not host:
        return None
    dom = browser.describe_element(settings,
                                   str(args.get("selector", "")))
    if dom is None or is_submit_like(dom):
        return None
    return host
