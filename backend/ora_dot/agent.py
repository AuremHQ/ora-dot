"""Agent loop — chat with the model, let it act, give it the results.

One turn:
  user message -> model -> (tool calls? run them, feed results back) -> answer
The model may call tools up to max_tool_rounds times. Every tool call is
audited by tools.run_tool. The final answer is saved as the assistant message.

If the model cannot be reached, the turn fails plainly — no invented reply.
"""

import json
import uuid

from . import audit, documents, memory, notes, skills, tools
from .config import Settings
from .database import Database
from .models import OllamaAdapter, OllamaError

SYSTEM_PROMPT = (
    "You are ORA dot, a local AI workspace on the user's own computer. "
    "You do what the user asks, on your own, using the tools. "
    "You can run shell commands and read and write files. "
    "You can also open public web pages with the browser tools and "
    "read them. "
    "After every action, say briefly what you did. "
    "If something fails, say so plainly and say what you tried. "
    "Never invent results you did not get from a tool. "
    "Keep answers short and simple."
)


def _new_conversation_id() -> str:
    return uuid.uuid4().hex[:12]


def get_history(db: Database, conversation_id: str) -> list[dict]:
    rows = db.query(
        "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def save_message(db: Database, conversation_id: str, role: str, content: str) -> None:
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        (conversation_id, role, content, audit.now_iso()),
    )


def ensure_conversation(db: Database, conversation_id: str | None, title: str) -> str:
    cid = conversation_id or _new_conversation_id()
    row = db.query_one("SELECT id FROM conversations WHERE id = ?", (cid,))
    if row is None:
        db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (cid, title[:80], audit.now_iso(), audit.now_iso()),
        )
    return cid


def run_chat(
    db: Database,
    settings: Settings,
    adapter: OllamaAdapter,
    message: str,
    conversation_id: str | None = None,
    skill_name: str | None = None,
    skill_registry: dict | None = None,
    actor: str = "ora-dot",
) -> dict:
    """Run one chat turn. Returns
    {reply, conversation_id, actions, skill, structured}.

    One skill per request: an explicit skill name wins, otherwise the
    skill is matched from the message, otherwise general-assistant.
    The model only sees that skill's tools, and its final answer is
    parsed into the skill's structured output when it is valid JSON —
    a plain-text answer still stands when parsing fails.
    """
    timer = audit.Timer()
    cid = ensure_conversation(db, conversation_id, message)
    save_message(db, cid, "user", message)

    registry = skill_registry if skill_registry is not None else skills.load_skills()
    skill = skills.match_skill(message, registry, explicit=skill_name)
    skill_tools = [s for s in tools.TOOL_SCHEMAS
                   if s["function"]["name"] in skill.tools]
    system_prompt = (
        SYSTEM_PROMPT
        + f"\n\nSkill: {skill.name} — {skill.description}\n"
        + skill.system_prompt
        + "\n\n"
        + skills.structured_instruction(skill)
    )
    # Phase 3 context — what the app knows, from the local stores.
    # Only APPROVED memory is ever shown to the model; proposed items
    # are invisible until the user approves them.
    context_parts: list[str] = []
    mem = memory.approved_context(db)
    if mem:
        context_parts.append(
            "What you know about the user (approved memory — the user "
            "asked you to remember these):\n" + mem
        )
    if skill.name in ("document-summarize", "document-draft", "document-compare"):
        docs = documents.list_documents(db)[:30]
        if docs:
            lines = "\n".join(
                f"- [{d['id']}] {d['title']} ({d['path']})" for d in docs
            )
            context_parts.append(
                "Documents in the store — use search_documents to find "
                "one, read_file to read it:\n" + lines
            )
    if skill.name in ("notes-organize", "workspace-plan"):
        note_rows = notes.list_notes(db)[:30]
        if note_rows:
            lines = "\n".join(
                f"- [{n['id']}] {n['title']}"
                + (f" (tags: {n['tags']})" if n["tags"] else "")
                for n in note_rows
            )
            context_parts.append(
                "Notes — use search_notes to find one:\n" + lines
            )
    if context_parts:
        system_prompt += "\n\n" + "\n\n".join(context_parts)

    history = get_history(db, cid)
    messages = [{"role": "system", "content": system_prompt}] + history
    actions: list[dict] = []
    reply = ""

    try:
        for _ in range(settings.max_tool_rounds + 1):
            msg = adapter.chat(messages, tools=skill_tools)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                reply = msg.get("content", "") or ""
                break
            messages.append(msg)
            for call in tool_calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                raw_args = fn.get("arguments", {})
                args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                result = tools.run_tool(db, settings, name, args, actor=actor)
                actions.append({"tool": name, "args": args, "result": result})
                messages.append(
                    {"role": "tool", "content": json.dumps(result, default=str)}
                )
        else:
            reply = "I did the steps above but stopped before answering — the tool rounds ran out."
    except OllamaError as e:
        reply = f"I could not reach the local model: {e}"
        audit.log_event(db, actor=actor, kind="chat", action="reply",
                        target=cid, detail=reply, status="failed",
                        duration_ms=timer.ms())
        save_message(db, cid, "assistant", reply)
        return {"reply": reply, "conversation_id": cid, "actions": actions,
                "skill": skill.name, "structured": None}

    if not reply:
        reply = "Done — see the actions above."
    structured = skills.parse_structured(reply, skill)
    save_message(db, cid, "assistant", reply)
    audit.log_event(db, actor=actor, kind="skill", action=skill.name,
                    target=cid,
                    detail=f"structured={'yes' if structured else 'no'}, "
                           f"{len(actions)} tool call(s)",
                    status="ok", duration_ms=timer.ms())
    audit.log_event(
        db, actor=actor, kind="chat", action="reply", target=cid,
        detail=f"reply {len(reply)} chars, {len(actions)} tool call(s)",
        status="ok", duration_ms=timer.ms(),
    )
    return {"reply": reply, "conversation_id": cid, "actions": actions,
            "skill": skill.name, "structured": structured}
