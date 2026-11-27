"""Profile pane (sidebar, Nov 2026): the owner's own settings, stored
locally, never sent anywhere.

What lives here:
- Display name + default model — the owner row (pairing.py owns the
  row; this module only reads it and routes updates through
  pairing.update_owner, so the validation stays in one place).
- Language preference — "en" (English) or "hinglish" (English with
  Hindi words, the way Dot already answers). Stored in the
  preferences table (database.py). The preference is saved and
  shown; it does NOT re-render the whole UI in Hinglish yet — the UI
  strings are hard-coded, and translating them is a separate job.
- Custom instructions + persona name (Dot v2 chat table-stakes) —
  the user's own words about how Dot should answer, and the name
  Dot goes by. Stored in the preferences table, read by the agent
  loop on every turn (agent._custom_instructions) and injected into
  the system prompt. Plain values only, never a secret.
- Security — the per-install desktop token. The repo has NO PIN: the
  desktop token (access.py, ``odd_`` + random, file mode 0600) is the
  app's credential, so "change PIN" here means rotating that token
  (access.rotate_desktop_token). The token value is never logged,
  never returned by any API, and never stored in the database.

Everything in this module is local-only at the API layer, like the
owner endpoints: only the desktop on this machine may change it.
"""

from pathlib import Path

from . import pairing
from .audit import now_iso
from .database import Database

# Language choices for the Profile pane. The values are what is
# stored; the labels are what the pane shows.
LANGUAGES = {
    "en": "English",
    "hinglish": "Hinglish (English + Hindi words)",
}

_DEFAULT_LANGUAGE = "en"
_LANGUAGE_KEY = "language"
_CUSTOM_INSTRUCTIONS_KEY = "custom_instructions"
_PERSONA_NAME_KEY = "persona_name"
# Custom instructions are injected into every turn's prompt, so
# they are capped — a pasted essay must not flood the context.
MAX_CUSTOM_INSTRUCTIONS = 2000
MAX_PERSONA_NAME = 40


def get_preference(db: Database, key: str, default: str | None = None) -> str | None:
    """One stored preference value, or the default when unset."""
    row = db.query_one(
        "SELECT value FROM preferences WHERE key = ?", (key,)
    )
    return row["value"] if row is not None else default


def set_preference(db: Database, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO preferences (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def get_profile(db: Database) -> dict:
    """The Profile pane's data: owner (or None before setup), the
    language preference, and security facts — never a secret value."""
    owner = pairing.get_owner(db)
    token_path = Path(db.path).parent / "desktop-token"
    return {
        "setup_done": owner is not None,
        "owner": owner,
        "language": get_preference(db, _LANGUAGE_KEY, _DEFAULT_LANGUAGE),
        "languages": [
            {"value": value, "label": label}
            for value, label in LANGUAGES.items()
        ],
        "custom_instructions": get_preference(
            db, _CUSTOM_INSTRUCTIONS_KEY, ""),
        "persona_name": get_preference(db, _PERSONA_NAME_KEY, ""),
        "security": {
            # Whether the per-install desktop token file exists. The
            # token itself is never read out here, let alone returned.
            "desktop_token_set": token_path.exists(),
        },
    }


def update_profile(
    db: Database,
    name: str | None = None,
    default_model: str | None = None,
    language: str | None = None,
    custom_instructions: str | None = None,
    persona_name: str | None = None,
) -> dict:
    """Change the display name, default model and/or language.
    Fails if the owner is not set up yet; an unknown language is
    rejected, not stored. Returns {"ok": True, "profile": ...} or
    {"ok": False, "error": ...} — the pairing.update_owner shape."""
    if language is not None and language not in LANGUAGES:
        return {
            "ok": False,
            "error": f"unknown language: {language}",
        }
    if custom_instructions is not None and (
            len(custom_instructions) > MAX_CUSTOM_INSTRUCTIONS):
        return {
            "ok": False,
            "error": f"custom instructions are over "
                     f"{MAX_CUSTOM_INSTRUCTIONS} characters",
        }
    if persona_name is not None and len(persona_name) > MAX_PERSONA_NAME:
        return {
            "ok": False,
            "error": f"persona name is over {MAX_PERSONA_NAME} characters",
        }
    if name is not None or default_model is not None:
        result = pairing.update_owner(
            db, name=name, default_model=default_model)
        if not result.get("ok"):
            return result
    if language is not None:
        set_preference(db, _LANGUAGE_KEY, language)
    if custom_instructions is not None:
        set_preference(db, _CUSTOM_INSTRUCTIONS_KEY,
                       custom_instructions.strip())
    if persona_name is not None:
        set_preference(db, _PERSONA_NAME_KEY, persona_name.strip())
    return {"ok": True, "profile": get_profile(db)}
