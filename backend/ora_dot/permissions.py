"""Per-site / per-tool permissions (v2 items 5.9, 13.4).

Two rule tables, both written ONLY by the user through the
token-protected API — never by the model, never by page or file
content (there is no tool that writes them, and the API validates the
mode). A site can never grant itself new powers: a site rule can only
narrow what Dot may do on that site, and an "allow" never bypasses
the user's approval gate for a change.

Modes — "allow" | "ask" | "deny":
- Tool rules (one row per tool): the default when no row exists is
  the existing behaviour (reads run at once, changes ask on a card).
  "deny" refuses the tool outright for agent-driven calls (chat /
  schedule / extension). A direct API call is the user doing it
  directly, so it is not blocked by a tool rule.
- Site rules (one row per site + browser tool): the site is the
  lowercased host of the page the tool acts on. "deny" refuses that
  browser tool on that site, whatever the tool rule says. "ask" is
  the default (existing gate behaviour). "allow" means "no extra
  block" — for a mutating tool it still goes through the approval
  gate; allow never executes anything on its own.

Resolution order (first refusal wins): tool deny -> site deny ->
existing gate behaviour. Refusals are audit-logged (content-free:
tool + site only) and return {"ok": False, "error": ...} with
"refused_by": "permission" so the UI can say plainly why nothing ran.
"""

from urllib.parse import urlparse

from .database import Database

MODES = ("allow", "ask", "deny")

# Browser tools a site rule can cover. Other tools have no site, so
# only the tool rule applies to them.
BROWSER_TOOLS = {
    "browser_open", "browser_read", "browser_click", "browser_fill",
    "browser_download", "browser_close",
}

# Origins that are the model acting (permission rules apply) vs the
# user acting directly (rules do not apply — the user typed it).
AGENT_ORIGINS = ("chat", "schedule", "extension")


def host_of(url: str | None) -> str:
    """Lowercased host of a URL, "" when there is none."""
    if not url:
        return ""
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


# --- tool rules ------------------------------------------------------------

def get_tool_mode(db: Database, tool: str) -> str:
    row = db.query_one(
        "SELECT mode FROM tool_permissions WHERE tool = ?", (tool,))
    return row["mode"] if row else "ask"


def set_tool_mode(db: Database, tool: str, mode: str) -> dict:
    if mode not in MODES:
        return {"ok": False, "error": f"mode must be one of {MODES}"}
    from . import audit
    db.execute(
        "INSERT INTO tool_permissions (tool, mode, updated_at) "
        "VALUES (?, ?, ?) ON CONFLICT(tool) DO UPDATE SET "
        "mode = excluded.mode, updated_at = excluded.updated_at",
        (tool, mode, audit.now_iso()),
    )
    return {"ok": True, "tool": tool, "mode": mode}


def list_tool_permissions(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT tool, mode, updated_at FROM tool_permissions ORDER BY tool")
    return [{"tool": r["tool"], "mode": r["mode"],
             "updated_at": r["updated_at"]} for r in rows]


def delete_tool_rule(db: Database, tool: str) -> dict:
    db.execute("DELETE FROM tool_permissions WHERE tool = ?", (tool,))
    return {"ok": True, "tool": tool}


# --- site rules ------------------------------------------------------------

def get_site_mode(db: Database, site: str, tool: str) -> str:
    row = db.query_one(
        "SELECT mode FROM site_permissions WHERE site = ? AND tool = ?",
        (site.lower(), tool))
    return row["mode"] if row else "ask"


def set_site_mode(db: Database, site: str, tool: str, mode: str) -> dict:
    if mode not in MODES:
        return {"ok": False, "error": f"mode must be one of {MODES}"}
    if tool not in BROWSER_TOOLS:
        return {"ok": False,
                "error": f"site rules cover browser tools only: "
                         f"{sorted(BROWSER_TOOLS)}"}
    site = (site or "").strip().lower()
    if not site:
        return {"ok": False, "error": "site must not be empty"}
    from . import audit
    db.execute(
        "INSERT INTO site_permissions (site, tool, mode, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(site, tool) DO UPDATE SET "
        "mode = excluded.mode, updated_at = excluded.updated_at",
        (site, tool, mode, audit.now_iso()),
    )
    return {"ok": True, "site": site, "tool": tool, "mode": mode}


def list_site_permissions(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT site, tool, mode, updated_at FROM site_permissions "
        "ORDER BY site, tool")
    return [{"site": r["site"], "tool": r["tool"], "mode": r["mode"],
             "updated_at": r["updated_at"]} for r in rows]


def delete_site_rule(db: Database, site: str, tool: str) -> dict:
    db.execute(
        "DELETE FROM site_permissions WHERE site = ? AND tool = ?",
        (site.lower(), tool))
    return {"ok": True, "site": site.lower(), "tool": tool}


def list_permissions(db: Database) -> dict:
    return {
        "tools": list_tool_permissions(db),
        "sites": list_site_permissions(db),
    }


# --- enforcement -----------------------------------------------------------

def check(db: Database, tool: str, site: str | None = None,
          origin: str | None = None) -> dict | None:
    """The permission check, run before a tool executes.

    Returns None when the call is clear, or a refusal dict. Rules
    apply only to agent-driven origins (chat / schedule / extension):
    a direct API call is the user doing it directly. A missing rule
    means "ask" — the existing gate behaviour decides.
    """
    if origin not in AGENT_ORIGINS:
        # Direct API calls (origin None), approved replays
        # (origin "approved"), and anything else non-agent: the user
        # doing it directly is never blocked by a rule.
        return None
    if get_tool_mode(db, tool) == "deny":
        return {
            "ok": False,
            "error": f"refused — the user set tool '{tool}' to deny. "
                     "Change it in Permissions to allow it again.",
            "refused_by": "permission",
            "refused_rule": f"tool:{tool}=deny",
        }
    if site and tool in BROWSER_TOOLS:
        if get_site_mode(db, site, tool) == "deny":
            return {
                "ok": False,
                "error": f"refused — the user set '{tool}' on '{site}' "
                         "to deny. Change it in Permissions to allow it "
                         "again.",
                "refused_by": "permission",
                "refused_rule": f"site:{site}:{tool}=deny",
            }
    return None
