"""Bot roster — named bots in the sidebar (Phase 1, MausBot borrow-list
item 1: multi-bot roster).

A bot is a persona + skill subset + model + voice + its own thread.
The main bot ("Dot") is the one assistant Dot has always been: all
skills, the default model. A bot's model is empty when it means "the
default" — the main bot stays qwen3:8b unless the owner picks
another default. A bot's skills list is empty when it means "all
skills". A bot's voice (Phase 6) is a local Piper voice id; empty
means the reply-language default voice, as before.

Storage is the same SQLite database as everything else (v21): the
`bots` table holds the roster, `conversations.bot_id` says which bot
a thread belongs to. Deleting a bot never deletes its chats — they
move to the main bot, like deleting a project never deletes its
conversations. The main bot cannot be deleted.

A bot's instructions are the user's own words (like the Profile
pane's custom instructions) — plain text, capped, never a secret.
"""

import json
import re
import uuid

from . import audit
from .database import Database, row_to_dict

MAIN_BOT_ID = "main"
MAX_NAME = 40
MAX_JOB = 120
MAX_INSTRUCTIONS = 4000
MAX_VOICE = 80
# A Piper voice id (en_US-lessac-medium). It becomes a filename in
# the voices dir, so the shape is strict: no separators, no dots,
# no leading dot — traversal is refused at save time.
VOICE_ID_RE = re.compile(
    r"^[A-Za-z]{2,3}_[A-Za-z]{2}-[A-Za-z0-9]+"
    r"-(?:x_low|low|medium|high)$")


def valid_voice_id(voice: str) -> bool:
    return bool(VOICE_ID_RE.match((voice or "").strip()))

# The starter roster, seeded by the v21 migration. Names and jobs are
# Teji's to rename or delete in the UI — the PR body proposes these
# three plus the main bot. Every subset includes general-assistant so
# greetings still work and the skill router's fallback stays inside
# the bot's own skills.
SEED_BOTS = [
    {
        "id": "main",
        "name": "Dot",
        "job": "Your everyday assistant — anything, any skill.",
        "instructions": "",
        "model": "",
        "voice": "",
        "skills": [],
    },
    {
        "id": "coder",
        "name": "Coder",
        "job": "Code: write it, fix it, review it, test it.",
        "instructions": (
            "You are the coding bot. Write, fix, review and test code. "
            "Keep answers short and show the exact change. When a file "
            "would change, say exactly what would change — a change "
            "never runs on your say-so alone."
        ),
        "model": "",
        "voice": "",
        "skills": ["code-explain", "code-write", "code-fix",
                   "code-review", "test-author", "astryx-ui",
                   "general-assistant"],
    },
    {
        "id": "researcher",
        "name": "Researcher",
        "job": "Look things up and sum up documents.",
        "instructions": (
            "You are the research bot. Search the web and the user's "
            "documents for current facts, and answer from what you "
            "found, with the link. If the sources do not say it, say "
            "so plainly — never guess."
        ),
        "model": "",
        "voice": "",
        "skills": ["research-public-web", "document-summarize",
                   "document-compare", "document-draft",
                   "general-assistant"],
    },
    {
        "id": "support",
        "name": "Support",
        "job": "Email, calendar, notes and day-to-day tasks.",
        "instructions": (
            "You are the support bot. Help with email, calendar, "
            "notes and everyday tasks. A draft stays a draft until "
            "the user says send — you never send on your own. A "
            "calendar event is created only after the user approves "
            "the exact event on its card."
        ),
        "model": "",
        "voice": "",
        "skills": ["email-assistant", "calendar-assistant",
                   "schedule-task", "notes-organize",
                   "general-assistant", "human-talk", "casual-chat"],
    },
]


def _public(row) -> dict:
    d = row_to_dict(row)
    try:
        d["skills"] = json.loads(d.get("skills_json") or "[]")
    except ValueError:
        d["skills"] = []
    if not isinstance(d["skills"], list):
        d["skills"] = []
    del d["skills_json"]
    return d


def list_bots(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT id, name, job, instructions, model, voice, "
        "skills_json, created_at, updated_at FROM bots "
        "ORDER BY id = 'main' DESC, created_at ASC, id ASC")
    return [_public(r) for r in rows]


def get_bot(db: Database, bot_id: str | None) -> dict | None:
    if not bot_id:
        return None
    row = db.query_one(
        "SELECT id, name, job, instructions, model, voice, "
        "skills_json, created_at, updated_at FROM bots WHERE id = ?",
        (bot_id,))
    return _public(row) if row is not None else None


def effective_model(bot: dict | None, default_model: str) -> str:
    """The model a turn under this bot runs on: the bot's own model
    when it picked one, else the default (qwen3:8b unless the owner
    changed it). A missing bot (None) is the main bot's behaviour."""
    if bot is not None and (bot.get("model") or "").strip():
        return bot["model"].strip()
    return default_model


def _validate(name: str | None, job: str | None,
              instructions: str | None, skills: list[str] | None,
              skill_names: set[str] | None,
              voice: str | None = None) -> str | None:
    """The first validation problem, or None when the values are
    fine. Model install / capability checks live in the API layer,
    which has the Ollama adapter — this module never talks to Ollama."""
    if name is not None:
        name = (name or "").strip()
        if not name:
            return "bot name is empty"
        if len(name) > MAX_NAME:
            return f"bot name is over {MAX_NAME} characters"
    if job is not None and len(job or "") > MAX_JOB:
        return f"bot job is over {MAX_JOB} characters"
    if instructions is not None and len(instructions or "") > MAX_INSTRUCTIONS:
        return f"bot instructions are over {MAX_INSTRUCTIONS} characters"
    if voice is not None:
        voice = (voice or "").strip()
        if voice and not valid_voice_id(voice):
            return ("bot voice must be a Piper voice id like "
                    "en_US-lessac-medium (or empty for the default)")
    if skills is not None:
        if not isinstance(skills, list) or not all(
                isinstance(s, str) and s.strip() for s in skills):
            return "bot skills must be a list of skill names"
        if skill_names is not None:
            unknown = sorted(set(skills) - skill_names)
            if unknown:
                return f"unknown skill(s): {', '.join(unknown)}"
    return None


def create_bot(db: Database, name: str, job: str = "",
              instructions: str = "", model: str = "",
              skills: list[str] | None = None,
              skill_names: set[str] | None = None,
              voice: str = "", bot_id: str | None = None) -> dict:
    name = (name or "").strip()
    job = (job or "").strip()
    instructions = (instructions or "").strip()
    model = (model or "").strip()
    skills = list(skills or [])
    voice = (voice or "").strip()
    error = _validate(name, job, instructions, skills, skill_names,
                      voice=voice)
    if error:
        return {"ok": False, "error": error}
    # bot_id is only for playbook import (preserve a free, safe id);
    # the API never passes it.
    if bot_id is not None and not re.match(
            r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", bot_id):
        return {"ok": False, "error": "bot id is not a safe id"}
    bot_id = bot_id or ("bot-" + uuid.uuid4().hex[:12])
    now = audit.now_iso()
    db.execute(
        "INSERT INTO bots (id, name, job, instructions, model, "
        "voice, skills_json, created_at, updated_at) VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (bot_id, name, job, instructions, model, voice,
         json.dumps(skills), now, now))
    bot = get_bot(db, bot_id)
    audit.log_event(db, actor="user", kind="bot", action="create",
                    target=name, detail=f"bot_id={bot_id}", status="ok")
    return {"ok": True, "bot": bot}


def update_bot(db: Database, bot_id: str, name: str | None = None,
               job: str | None = None, instructions: str | None = None,
               model: str | None = None,
               skills: list[str] | None = None,
               skill_names: set[str] | None = None,
               voice: str | None = None) -> dict:
    row = get_bot(db, bot_id)
    if row is None:
        return {"ok": False, "error": f"bot {bot_id} not found"}
    new_name = (name.strip() if name is not None else row["name"])
    new_job = (job.strip() if job is not None else row["job"])
    new_instructions = (instructions.strip() if instructions is not None
                        else row["instructions"])
    new_model = (model.strip() if model is not None else row["model"])
    new_skills = list(skills) if skills is not None else row["skills"]
    new_voice = (voice.strip() if voice is not None
                 else row.get("voice") or "")
    error = _validate(new_name, new_job, new_instructions, new_skills,
                      skill_names, voice=new_voice)
    if error:
        return {"ok": False, "error": error}
    db.execute(
        "UPDATE bots SET name = ?, job = ?, instructions = ?, model = ?, "
        "voice = ?, skills_json = ?, updated_at = ? WHERE id = ?",
        (new_name, new_job, new_instructions, new_model, new_voice,
         json.dumps(new_skills), audit.now_iso(), bot_id))
    bot = get_bot(db, bot_id)
    audit.log_event(db, actor="user", kind="bot", action="update",
                    target=new_name, detail=f"bot_id={bot_id}", status="ok")
    return {"ok": True, "bot": bot}


def delete_bot(db: Database, bot_id: str) -> dict:
    """Delete a bot. Its chats are never deleted — they move to the
    main bot, the same rule as deleting a project. The main bot
    cannot be deleted: it is the fallback every chat has."""
    if bot_id == MAIN_BOT_ID:
        return {"ok": False, "error": "the main bot cannot be deleted"}
    row = get_bot(db, bot_id)
    if row is None:
        return {"ok": False, "error": f"bot {bot_id} not found"}
    db.execute(
        "UPDATE conversations SET bot_id = ? WHERE bot_id = ?",
        (MAIN_BOT_ID, bot_id))
    db.execute("DELETE FROM bots WHERE id = ?", (bot_id,))
    audit.log_event(db, actor="user", kind="bot", action="delete",
                    target=row["name"], detail=f"bot_id={bot_id}",
                    status="ok")
    return {"ok": True, "bot": row}


def seed_bots(conn) -> None:
    """Insert the starter roster. Used by the v21 migration; safe to
    run twice (existing ids are left alone)."""
    now = audit.now_iso()
    # v21 seeds before v24 adds bots.voice on a fresh database —
    # insert with the columns that exist right now.
    columns = {r[1] for r in conn.execute("PRAGMA table_info(bots)")}
    if "voice" not in columns:
        for bot in SEED_BOTS:
            conn.execute(
                "INSERT OR IGNORE INTO bots (id, name, job, "
                "instructions, model, skills_json, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (bot["id"], bot["name"], bot["job"],
                 bot["instructions"], bot["model"],
                 json.dumps(bot["skills"]), now, now))
        return
    for bot in SEED_BOTS:
        conn.execute(
            "INSERT OR IGNORE INTO bots (id, name, job, instructions, "
            "model, voice, skills_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (bot["id"], bot["name"], bot["job"], bot["instructions"],
             bot["model"], bot.get("voice", ""),
             json.dumps(bot["skills"]), now, now))
