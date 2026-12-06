"""Connector registry (Dot v2, lane G — item 8.x).

One interface every connector plugs into, so the follow-ups
(Google Calendar 8.2, Outlook/IMAP 8.3, CalDAV 8.4) do not each
invent their own status shape, token storage, or pane:

- ``list_connectors(settings, db)`` — every known connector with
  its status: ``connected`` / ``not_connected`` / ``not_configured``
  / ``planned``. The Connectors pane renders exactly this list.
- A connector is a small module with ``status(settings, db)`` and,
  when it sends anything, a gate: no connector action runs without
  the user's explicit approval for that action (see gmail.py).

Gmail (8.1) is the only live connector in this lane. Calendar and
Outlook are registered here as ``planned`` so the pane says so
honestly instead of pretending they exist.
"""

from . import gmail
from .config import Settings
from .database import Database

# name -> (module with .status(), label, capabilities)
_KNOWN = {
    "gmail": (gmail, "Gmail", ["read", "search", "draft", "send"]),
}


def list_connectors(settings: Settings, db: Database) -> list[dict]:
    out = []
    for name, (module, label, capabilities) in _KNOWN.items():
        st = module.status(settings, db)
        out.append({
            "name": name,
            "label": label,
            "capabilities": capabilities,
            "configured": st.get("configured", False),
            "connected": st.get("connected", False),
            "account": st.get("account"),
            "status": ("connected" if st.get("connected")
                       else "not_configured" if not st.get("configured")
                       else "not_connected"),
            "setup_steps": st.get("setup_steps") or [],
        })
    out.append({
        "name": "google-calendar",
        "label": "Google Calendar",
        "capabilities": ["read", "schedule"],
        "configured": False,
        "connected": False,
        "account": None,
        "status": "planned",
        "setup_steps": [("Planned follow-up (item 8.2) — not built yet. "
                        "It will reuse Gmail's Google sign-in.")],
    })
    out.append({
        "name": "outlook-imap",
        "label": "Outlook / IMAP",
        "capabilities": ["read", "search", "draft", "send"],
        "configured": False,
        "connected": False,
        "account": None,
        "status": "planned",
        "setup_steps": ["Planned follow-up (item 8.3) — not built yet."],
    })
    return out
