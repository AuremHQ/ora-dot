"""Context-window management (Dot v2 lane A: 3.5 / 3.6 / 3.7 / 3.2).

The problem it solves: Dot used to send the FULL history on every
turn with no num_ctx, so a long chat either overflowed the model's
window or crawled. Now every turn is budgeted:

- Token counts are REAL when the Qwen3 tokenizer loaded (Part E
  G25 — tokenizer.py, cached in the data dir) and are always
  labelled exact in the usage report; when the tokenizer cannot
  load, counts fall back to the chars/4 estimate and are always
  labelled "≈" in the UI. The estimate is conservative on purpose:
  it over-counts short English words slightly, so the real prompt
  stays inside the window.
- The budget is num_ctx minus the reply reserve (config). The newest
  turns are kept first; the oldest are dropped from the prompt ONLY
  (storage is untouched — older chats never vanish).
- Dropped turns are never a hard failure ("CHAT MEMORY FULL" never
  appears). Instead the dropped turns are summarised in the
  background after the turn (one short local model call) and the
  summary is prepended to the next turn's prompt — so the model
  still knows what the chat was about. If summarising fails for any
  reason, the prompt carries a plain note ("earlier messages
  omitted") and the turn still runs.
- The summary is stored per conversation (conversations.summary,
  schema v12) and is what "pick up where you left off" shows: the
  next session starts with the summary in context.

Nothing here raises on bad input: empty history, a zero budget, a
dead model all degrade to "send what fits, note the rest".
"""

import asyncio

from .audit import now_iso
from .database import Database

# Rough chars-per-token for English/Hinglish chat text. No tokenizer
# is bundled with Dot, so this is an estimate — always shown with ≈.
CHARS_PER_TOKEN = 4

# The summariser only ever reads this many chars of dropped history
# (newest dropped turns first) and only ever writes this many chars
# of summary. Keeps the background call cheap and the stored summary
# short enough to prepend on every turn.
SUMMARISE_INPUT_MAX_CHARS = 8000
SUMMARY_MAX_CHARS = 1200

SUMMARISE_PROMPT = (
    "Summarise this earlier part of a chat in at most 5 short lines. "
    "Keep only facts the user stated, decisions made, and open tasks — "
    "no greeting, no preamble, no advice. If there is nothing worth "
    "remembering, reply with exactly: nothing to remember."
)


def estimate_tokens(text: str) -> int:
    """Estimated tokens for a string. 0 for empty text."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


# Earlier-round tool results are carried to the model in short form:
# a browser page or file read is ~1.5k tokens, and a multi-step task
# used to re-send every one of them in full on every round.
OLD_TOOL_RESULT_CHARS = 1200
_MIN_OLD_TOOL_CHARS = 100


def condense_old_tool_results(messages: list[dict],
                              limit: int = OLD_TOOL_RESULT_CHARS) -> int:
    """Shorten tool results from EARLIER rounds, in place. The newest
    round (the tool messages after the last assistant tool call) stays
    whole, so the model reads what it just fetched in full. Returns how
    many results were shortened. Idempotent: a shortened result is
    already within the limit. The user-facing record of the action
    (the actions list) is a separate copy and is never touched."""
    limit = max(_MIN_OLD_TOOL_CHARS, int(limit))
    last_call = -1
    for i, m in enumerate(messages):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            last_call = i
    changed = 0
    for i in range(last_call):
        m = messages[i]
        content = m.get("content")
        if m.get("role") != "tool" or not isinstance(content, str):
            continue
        if len(content) <= limit:
            continue
        marker = f"\n...[earlier tool result shortened, {len(content)} chars]"
        messages[i] = {**m, "content": content[:limit - len(marker)] + marker}
        changed += 1
    return changed


_STAMP_PREFIX = "[Current date and time on this PC:"


def stamp_now(messages: list[dict], now=None) -> None:
    """Tell the model the local date, time and UTC offset, for the
    model only (the stored chat never carries it). The model otherwise
    guesses today's date from its training data.

    It goes in its own small system message placed right BEFORE the
    newest user message: the user's own text is never altered, and the
    system prompt and older history stay byte-identical from turn to
    turn, so the model's prompt cache stays valid up to this point."""
    from datetime import datetime
    now = now or datetime.now().astimezone()
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") != "user":
            continue
        if not isinstance(m.get("content"), str):
            return
        prev = messages[i - 1] if i > 0 else None
        if (prev is not None and prev.get("role") == "system"
                and str(prev.get("content", "")).startswith(_STAMP_PREFIX)):
            return
        off = now.strftime("%z") or "+0000"
        zone = f"UTC{off[:3]}:{off[3:5]}"
        name = now.tzname() or ""
        stamp = (f"{_STAMP_PREFIX} {now.strftime('%A %Y-%m-%d %H:%M')}, "
                 f"{zone}{f' ({name})' if name and name != zone else ''}]")
        messages.insert(i, {"role": "system", "content": stamp})
        return


def estimate_messages_tokens(messages: list[dict], counter=None) -> int:
    """Estimated tokens for a list of {role, content} messages. With
    a TokenCounter (Part E G25) the count is real; without one it is
    the chars/4 estimate, as before."""
    count = counter.count if counter is not None else estimate_tokens
    return sum(count(str(m.get("content") or "")) for m in messages)


def select_history(history: list[dict], budget_tokens: int,
                   max_messages: int = 30, counter=None) -> tuple[list[dict], int]:
    """Newest history that fits the token budget and the message cap.

    Returns (kept, dropped_count). Kept is in original order. The
    30-message cap is the truthfulness lane's injection cap — the
    budget is applied on top of it, so a turn with a few very long
    messages is trimmed by tokens too. A non-positive budget keeps
    nothing (the caller still sends the system prompt).
    """
    if not history or budget_tokens <= 0:
        return [], len(history)
    count = counter.count if counter is not None else estimate_tokens
    kept: list[dict] = []
    used = 0
    # Walk newest-first, then restore order.
    for msg in reversed(history[-max_messages:]):
        cost = count(str(msg.get("content") or ""))
        if kept and used + cost > budget_tokens:
            break
        kept.append(msg)
        used += cost
    kept.reverse()
    dropped = len(history) - len(kept)
    return kept, dropped


def build_prompt_messages(system_prompt: str, history: list[dict],
                          summary: str, num_ctx: int,
                          reserve_tokens: int,
                          max_messages: int = 30,
                          counter=None) -> tuple[list[dict], dict, list[dict]]:
    """Assemble the prompt for one turn + its usage report + the
    dropped turns (for the background summary).

    Layout: system prompt, then (when one exists) the stored session
    summary as a second system message, then the newest history that
    fits. The usage dict is what the context meter shows and what the
    run result carries — with a TokenCounter (Part E G25) the numbers
    are real ("tokenizer": "qwen3", "exact": true); without one they
    are the chars/4 estimate ("tokenizer": "estimate").
    """
    limit = max(1024, int(num_ctx or 8192))
    reserve = max(0, int(reserve_tokens or 0))
    budget = max(0, limit - reserve)
    count = counter.count if counter is not None else estimate_tokens
    system_tokens = count(system_prompt)
    summary_text = (summary or "").strip()
    summary_tokens = count(summary_text) if summary_text else 0
    history_budget = max(0, budget - system_tokens - summary_tokens)
    kept, dropped = select_history(history, history_budget, max_messages,
                                   counter=counter)
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    if summary_text:
        messages.append({
            "role": "system",
            "content": "Earlier in this chat (summarised — the full "
                       "messages are still saved):\n" + summary_text,
        })
    messages.extend(kept)
    used = system_tokens + summary_tokens + estimate_messages_tokens(
        kept, counter=counter)
    usage = {
        "used_tokens_est": used,
        "limit_tokens": limit,
        "reserve_tokens": reserve,
        "percent": round(100.0 * used / limit, 1) if limit else 0.0,
        "history_messages": len(kept),
        "dropped_messages": dropped,
        "truncated": dropped > 0,
        "summary_used": bool(summary_text),
        # Part E G25: which ruler measured these numbers.
        "tokenizer": counter.name if counter is not None else "estimate",
        "exact": bool(counter is not None and counter.exact),
    }
    dropped_msgs = history[:len(history) - len(kept)] if dropped else []
    return messages, usage, dropped_msgs


def context_usage(system_prompt: str, history: list[dict], summary: str,
                  num_ctx: int, reserve_tokens: int, counter=None) -> dict:
    """Usage report for a stored history, without building a prompt.
    Used by GET /api/conversations/{id} for the meter."""
    _, usage, _ = build_prompt_messages(system_prompt, history, summary,
                                       num_ctx, reserve_tokens,
                                       counter=counter)
    return usage


# --- stored session summaries (3.2) ------------------------------------

def get_summary(db: Database, conversation_id: str) -> str:
    row = db.query_one(
        "SELECT summary FROM conversations WHERE id = ?", (conversation_id,))
    if row is None:
        return ""
    try:
        return row["summary"] or ""
    except (KeyError, TypeError, IndexError):
        return ""


def save_summary(db: Database, conversation_id: str, summary: str) -> None:
    text = (summary or "").strip()[:SUMMARY_MAX_CHARS]
    db.execute(
        "UPDATE conversations SET summary = ?, updated_at = ? WHERE id = ?",
        (text, now_iso(), conversation_id),
    )


async def summarise_dropped(adapter, dropped: list[dict]) -> str | None:
    """Summarise dropped turns with the local model. Returns None on
    any failure — the caller falls back to the plain omission note.
    Never raises, never blocks a chat turn (it runs in the
    background, after the reply is saved)."""
    if not dropped:
        return None
    text = "\n".join(
        f"{m.get('role', '')}: {str(m.get('content') or '')[:1000]}"
        for m in dropped
    )[:SUMMARISE_INPUT_MAX_CHARS]
    if not text.strip():
        return None
    try:
        if hasattr(adapter, "achat"):
            msg = await adapter.achat([
                {"role": "system", "content": SUMMARISE_PROMPT},
                {"role": "user", "content": text},
            ])
        else:
            msg = await asyncio.to_thread(
                adapter.chat, [
                    {"role": "system", "content": SUMMARISE_PROMPT},
                    {"role": "user", "content": text},
                ])
        out = str((msg or {}).get("content") or "").strip()
        if not out or out.lower() == "nothing to remember.":
            return None
        return out[:SUMMARY_MAX_CHARS]
    except Exception:  # noqa: BLE001 — summarising must never fail a turn
        return None


async def refresh_summary_if_needed(db: Database, settings,
                                    adapter, conversation_id: str,
                                    dropped: list[dict]) -> None:
    """Background job: summarise the turns this turn dropped from the
    prompt and store the result for the next turn. No-op when nothing
    was dropped. Never raises."""
    if not dropped:
        return
    try:
        summary = await summarise_dropped(adapter, dropped)
        if summary:
            save_summary(db, conversation_id, summary)
    except Exception:  # noqa: BLE001 — background work must never raise
        return
