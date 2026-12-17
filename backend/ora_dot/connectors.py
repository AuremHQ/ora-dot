"""Connector registry (Dot v2, lane G — item 8.x).

One interface every connector plugs into, so the follow-ups
(Outlook/IMAP 8.3, CalDAV 8.4) do not each invent their own status
shape, token storage, or pane:

- ``list_connectors(settings, db)`` — every known connector with
  its status: ``connected`` / ``not_connected`` / ``not_configured``
  / ``planned``. The Connectors pane renders exactly this list.
- A connector is a small module with ``status(settings, db)`` and,
  when it sends anything, a gate: no connector action runs without
  the user's explicit approval for that action (see gmail.py).

Gmail (8.1) and Google Calendar (8.2, Phase 4) are live. Calendar
reuses Gmail's Google sign-in (same desktop OAuth client, own
consent + token row). Outlook is registered here as ``planned``
so the pane says so honestly instead of pretending it exists.
"""

from . import gmail, google_calendar, social_accounts
from .config import Settings
from .database import Database

# name -> (module with .status(), label, capabilities)
_KNOWN = {
    "gmail": (gmail, "Gmail", ["read", "search", "draft", "send"]),
    "google-calendar": (google_calendar, "Google Calendar",
                        ["read", "schedule"]),
}


def _instagram_status(settings: Settings) -> dict:
    accounts = [a for a in social_accounts.list_accounts(settings.data_dir)
                if a["platform"] == "instagram"]
    return {
        "configured": True,
        "connected": bool(accounts),
        "account": accounts[0]["account_id"] if accounts else None,
        "setup_steps": ([] if accounts else
                        [("Add the Instagram account in Settings "
                          "(account + credential go to the vault).")]),
    }


def list_connectors(settings: Settings, db: Database) -> list[dict]:
    out = []
    for name, (module, label, capabilities) in _KNOWN.items():
        try:
            st = module.status(settings, db)
        except Exception as e:  # noqa: BLE001 — one broken
            # connector must not kill the whole pane; say so honestly.
            out.append({
                "name": name, "label": label,
                "capabilities": capabilities, "configured": False,
                "connected": False, "account": None, "status": "error",
                "setup_steps": [f"Status check failed: {e}"],
            })
            continue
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
    ig = _instagram_status(settings)
    out.append({
        "name": "instagram", "label": "Instagram",
        "capabilities": ["post"],
        "configured": ig["configured"], "connected": ig["connected"],
        "account": ig["account"],
        "status": "connected" if ig["connected"] else "not_connected",
        "setup_steps": ig["setup_steps"],
    })
    for name, label, caps, note in (
            ("facebook", "Facebook", ["post"],
             "Planned — no Facebook connector built yet."),
            ("outlook-imap", "Outlook / IMAP",
             ["read", "search", "draft", "send"],
             "Planned follow-up (item 8.3) — not built yet.")):
        out.append({
            "name": name, "label": label, "capabilities": caps,
            "configured": False, "connected": False, "account": None,
            "status": "planned", "setup_steps": [note],
        })
    return out
