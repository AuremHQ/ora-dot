"""Cross-turn memory of what the tools did.

Chat history keeps only the words. Without this, "us file me" or "wo
command" on the next turn points at something the model can no longer
see. After every saved turn the tools that ran (name + target + ok or
failed — never file content, never output) are stored as one audit row;
the next prompt gets a short system note built from the last few.

No new table: audit.log_event is the only writer, rows are keyed by the
conversation id in ``target``. Targets are masked with guard.mask_secrets.
"""

from __future__ import annotations

import json

from . import audit, guard
from .database import Database

KIND = "turn-tools"
MAX_TURNS = 4          # how many earlier tool turns the note covers
MAX_ITEMS = 8          # tools listed per turn
_MAX_TARGET = 120


def _target(name: str, args: dict) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("path", "url", "query", "name", "title"):
        v = args.get(key)
        if v:
            return str(v)
    cmd = args.get("command")
    if cmd:
        from . import shell_run
        return " ".join(shell_run.programs(str(cmd)))
    return ""


def _item(settings, action: dict) -> dict:
    result = action.get("result")
    ok = isinstance(result, dict) and result.get("ok") is True
    tgt = guard.mask_secrets(settings, _target(str(action.get("tool", "")),
                                     action.get("args") or {}))
    return {"tool": str(action.get("tool", ""))[:40],
            "target": tgt[:_MAX_TARGET], "ok": ok}


def record(db: Database, settings, conversation_id: str, actor: str,
           actions: list[dict]) -> None:
    """Store this turn's tools. Nothing when no tool ran."""
    items = [_item(settings, a) for a in (actions or []) if isinstance(a, dict)]
    if not items:
        return
    audit.log_event(db, actor=actor, kind=KIND, action="record",
                    target=conversation_id,
                    detail=json.dumps(items[:MAX_ITEMS]))


def recall(db: Database, conversation_id: str) -> str:
    """A short note about the last few turns' tools, or ''."""
    rows = db.query(
        "SELECT detail FROM audit_events WHERE kind = ? AND target = ? "
        "ORDER BY id DESC LIMIT ?", (KIND, conversation_id, MAX_TURNS))
    lines: list[str] = []
    for row in reversed(rows):
        try:
            items = json.loads(row["detail"])
        except (ValueError, TypeError):
            continue
        parts = [f"{i['tool']} {i['target']} ({'ok' if i['ok'] else 'failed'})"
                 .replace("  ", " ") for i in items if isinstance(i, dict)]
        if parts:
            lines.append("- " + "; ".join(parts))
    if not lines:
        return ""
    return ("Tools that ran in earlier turns of this chat (only the names "
            "and targets are kept, not the content — run the tool again "
            "if you need the content):\n" + "\n".join(lines))
