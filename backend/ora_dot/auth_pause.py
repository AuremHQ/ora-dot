"""CV-2: when a service rejects the saved token (401/403), work for that
service pauses FOR THAT RUN until a new token is saved. Other work
(reading files, listing folders, other services) goes on.

In-process and per run: a run key (the chat run id / task id) -> the
services paused in it. A direct API call has no run key and is never
paused. Saving a new credential for the service clears it everywhere.
No secret is stored here — only service names and run keys.
"""

import threading

# tool-name prefix -> (service id, credential kind). Only services whose
# token lives in the vault credential card. Gmail uses its own OAuth
# sign-in (the "connectors" setup button), so it is not here.
SERVICES = {"github_": ("github", "pat")}

_lock = threading.Lock()
_paused: dict[str, set[str]] = {}


def service_for_tool(tool: str) -> tuple[str, str] | None:
    for prefix, svc in SERVICES.items():
        if (tool or "").startswith(prefix):
            return svc
    return None


def pause(service: str, run_key: str | None) -> None:
    if not run_key:
        return
    with _lock:
        _paused.setdefault(service, set()).add(str(run_key))


def is_paused(service: str, run_key: str | None) -> bool:
    if not run_key:
        return False
    with _lock:
        return str(run_key) in _paused.get(service, ())


def clear(service: str) -> None:
    """A new credential was saved: the service works again everywhere."""
    with _lock:
        _paused.pop(service, None)


def service_for_site(site: str) -> str | None:
    """The paused-service id for a vault site (github.com -> github)."""
    site = (site or "").strip().lower()
    return "github" if site == "github.com" else None
