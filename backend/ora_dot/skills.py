"""Skills — bounded declarative packages for ORA dot (Phase 2).

A skill is a small JSON file in ``backend/ora_dot/skills/`` — data, not
code. Each skill says:

- ``name`` — the skill id (must match the file name).
- ``description`` — one line, shown to the user.
- ``keywords`` — words and phrases that route a request to this skill.
- ``tools`` — the tools this skill may use (a subset of the tools the
  app has: shell, files, memory, documents, notes, browser). This is
  an ALLOWLIST enforced in code by ``tools.run_tool`` (G32, v2) — the
  model only ever sees these tools' schemas, and a tool call naming
  anything else is refused at dispatch, so a poisoned page or a
  confused model cannot push a run outside its skill (a browser run
  can use the network but never the shell).
- ``system_prompt`` — extra instructions for the model while this skill
  is active.
- ``output`` — the structured result the skill returns: a list of fields
  (name, type, description). The model is asked to return its final
  answer as one JSON object with exactly those fields.

One skill per request. The agent picks the skill by keyword match
(explicit ``skill`` in the request wins; anything unmatched falls back
to ``general-assistant``). No approval cards — the audit log is the
record of what the skill did, same as every other action.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import intent_rules

SKILLS_DIR = Path(__file__).resolve().parent / "skills"

# Dot v2 (2026-11-24): the shell is back behind the approval gate, so
# skills may list it again — a skill that does must still pass the
# gate, and the gate refuses anything the user did not approve.
KNOWN_TOOLS = {
    "read_file", "write_file", "list_dir",
    # Phase 3: memory proposes, document store, notes.
    "remember", "request_credential", "approval_status", "search_documents", "save_document",
    "search_notes", "search_chats", "recover_saved_item", "store_inventory",
    "persistence_metric", "save_note",
    # Phase 4: the isolated browser worker.
    "browser_open", "browser_read", "browser_click", "browser_fill",
    "browser_download", "browser_close",
    # No-refusal lane: public web search (ddgs) — a read, never a
    # change; the model uses it for current facts instead of refusing.
    "web_search",
    # Lane K (4.5): screenshot of the open page (a read, no gate).
    "browser_screenshot", "browser_snapshot", "browser_wait",
    # Dot v2: gated shell + delete, GUI control, scheduler.
    "shell", "delete_file",
    "gui_move", "gui_click", "gui_double_click", "gui_scroll",
    "gui_type", "gui_key",
    "schedule_task",
    # Phase 2 (Dot Automations): creating a trigger in chat — the
    # same one-time-approval rule as schedule_task, never a gated
    # change (see gates.MUTATING_TOOLS: it is not there).
    "create_trigger",
    # Phase 2 (Media Studio): banner / image / video / audio tools.
    "media_banner", "media_image_resize", "media_video_trim",
    "media_audio_trim",
    # Lane G (connectors): Gmail tools. Reads run at once; draft and
    # send are gated changes (see gates.MUTATING_TOOLS).
    "gmail_search", "gmail_read", "gmail_draft", "gmail_send",
    # Phase 4 (connected apps): Google Calendar tools. The read
    # runs at once; the create is a gated change (see
    # gates.MUTATING_TOOLS) and is held in scheduled runs.
    "calendar_list_events", "calendar_create_event",
    # T5-read (dot-gaps gap 1/5a): GitHub READ tools. Reads run at
    # once. T5-write adds the visibility-change tool below — a
    # change, gated (see gates.MUTATING_TOOLS).
    "github_list_repos", "github_get_repo", "github_scan_repo",
    # T5-write (dot-gaps gap 5a): GitHub WRITE tool. A change — the
    # chat gate holds it for an approval card (gates.MUTATING_TOOLS).
    "github_set_repo_visibility",
    # Lane 4 (2026-12-18): create-repo WRITE tool, gated the
    # same way (gates.MUTATING_TOOLS + NEVER_AUTO_RUN).
    "github_create_repo",
    # Vision link (2026-12-16): read an attached photo/screenshot —
    # OCR first (Windows built-in, 0 GB), scene VLM only if the
    # model is already on the PC. A read, never a download.
    "vision_read_image",
}
FIELD_TYPES = {"string", "array", "number", "boolean"}
# Browser-task signals (truthfulness fix, Nov 2026): phrases that
# mean "do it on a website for me", in English and Hinglish/Roman
# Urdu. Used by match_skill (browser-agent keywords live in the skill
# JSON; these drive the chat-loop Browser Agent offer and the
# research-public-web tie-break below).
BROWSER_TASK_SIGNALS = (
    "do it for me", "you do it", "can you do it", "do it in the browser",
    "log in", "login", "sign in", "create a repository",
    "new repository", "create a repo", "show me", "card",
    "kar do", "bana do", "bnana hai", "mere liye", "open it for me",
    "browse for me", "browser agent",
)
# Action verbs: when the message also has one of these, a web task
# beats web research (D-5). "buy" is deliberately absent — the
# browser-agent prompt refuses purchases, so a buy never routes
# there as an action.
BROWSER_ACTION_VERBS = (
    "create", "log in", "sign in", "download", "fill", "submit",
    "open", "change", "move",
)

FALLBACK_SKILL = "general-assistant"

# The 23-skill starter pack, in order. Order is the tie-breaker when two
# skills match the same number of keywords. casual-chat is LAST on
# purpose: its greeting keywords ("hello", "hey") are substrings of
# ordinary words ("they"), so any other skill that scores at all wins
# the tie; a pure greeting scores only for casual-chat. human-talk
# sits just before it for the same reason. multi-agent-workflow sits
# right after workspace-plan: its keywords are specific ("multi-agent",
# "split the work"), and a plain "plan" request still routes to
# workspace-plan because it comes first.
STARTER_SKILLS = [
    "general-assistant",
    "code-explain",
    "code-write",
    # Astryx UI joins as the 21st skill — it builds frontend UI with
    # Meta's Astryx design system via its CLI, gated on React 19+.
    # It sits right after code-write: a request naming Astryx ("Build
    # a settings page with Astryx") must win over code-write, whose
    # keywords never mention Astryx, so placement here is safe.
    "astryx-ui",
    "code-fix",
    "code-review",
    "test-author",
    "document-summarize",
    # Vision assistant (2026-12-16): photo/screenshot attach ho to
    # yahi skill — keywords (photo, image, screenshot, tasveer, ocr)
    # kisi aur skill ke shabd nahi churate. Registry me hona hi
    # gap gate ko batata hai ki vision ability hai (forge loop band).
    "vision-assistant",
    "document-draft",
    "document-compare",
    "research-public-web",
    "workspace-plan",
    "multi-agent-workflow",
    # PROOFCHAIN v2 joins as the 23rd skill — proof-driven coding
    # (chain, states, ledger, artifact IDs). Its keywords are
    # specific ("proofchain", "refine this file"), so placement
    # after multi-agent-workflow steals no other skill's words.
    "proofchain",
    "notes-organize",
    "files-organize",
    "spreadsheet-analyze",
    "schedule-task",
    "browser-agent",
    "email-assistant",
    # Phase 4 (connected apps): calendar-assistant joins as the
    # 22nd skill, right after email-assistant — the two Google
    # connectors sit together. Its keywords (calendar, meeting,
    # appointment, event) never steal schedule-task's words
    # ("schedule", "remind me"), so placement here is safe.
    "calendar-assistant",
    # House rule (human talk): a 0-tool skill for open-ended human
    # conversation — feelings, jokes, "how are you". It sits just
    # before casual-chat so a greeting still wins its own tie, and
    # any skill that scores at all wins over both.
    "human-talk",
    "casual-chat",
]


class SkillError(ValueError):
    """A skill file is missing something or says something wrong."""


@dataclass
class SkillField:
    name: str
    type: str
    description: str


@dataclass
class Skill:
    name: str
    description: str
    keywords: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    system_prompt: str = ""
    output_fields: list[SkillField] = field(default_factory=list)

    def public(self) -> dict:
        """What the API shows for one skill (everything except internals)."""
        return {
            "name": self.name,
            "description": self.description,
            "tools": list(self.tools),
            "output_fields": [
                {"name": f.name, "type": f.type, "description": f.description}
                for f in self.output_fields
            ],
        }


# Chat-only skills: greetings and open-ended human conversation.
# P0: these have NO tools (tools: []) — a greeting or a chat must
# not offer the model any tool. Enforced in parse_skill below.
CHAT_ONLY_SKILLS = ("casual-chat", "human-talk")


def _require_str(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SkillError(f"{where}: '{key}' must be a non-empty string")
    return value


def _require_str_list(data: dict, key: str, where: str) -> list[str]:
    value = data.get(key)
    if not isinstance(value, list) or not all(
        isinstance(v, str) and v.strip() for v in value
    ):
        raise SkillError(f"{where}: '{key}' must be a list of non-empty strings")
    return value


def parse_skill(data: dict, where: str) -> Skill:
    """Validate one skill dict (from a JSON file) and build a Skill."""
    name = _require_str(data, "name", where)
    description = _require_str(data, "description", where)
    keywords = _require_str_list(data, "keywords", where)
    tools = _require_str_list(data, "tools", where)
    # P0: casual-chat / human-talk have NO tools (tools: []) — a
    # greeting or a chat must not offer the model any tool. None / a
    # non-list is still rejected by _require_str_list above; only an
    # empty list is allowed here.
    if name in CHAT_ONLY_SKILLS and tools:
        raise SkillError(
            f"{where}: '{name}' is a chat-only skill and must have "
            f"no tools (tools: []), got {tools}")
    unknown = sorted(set(tools) - KNOWN_TOOLS)
    if unknown:
        raise SkillError(f"{where}: unknown tool(s): {', '.join(unknown)}")
    system_prompt = _require_str(data, "system_prompt", where)

    raw_fields = data.get("output_fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise SkillError(f"{where}: 'output_fields' must be a non-empty list")
    fields = []
    seen = set()
    for i, raw in enumerate(raw_fields):
        if not isinstance(raw, dict):
            raise SkillError(f"{where}: output_fields[{i}] must be an object")
        fname = _require_str(raw, "name", f"{where} output_fields[{i}]")
        ftype = _require_str(raw, "type", f"{where} output_fields[{i}]")
        if ftype not in FIELD_TYPES:
            raise SkillError(
                f"{where}: output_fields[{i}] type must be one of "
                f"{sorted(FIELD_TYPES)}, got '{ftype}'"
            )
        fdesc = _require_str(raw, "description", f"{where} output_fields[{i}]")
        if fname in seen:
            raise SkillError(f"{where}: duplicate output field '{fname}'")
        seen.add(fname)
        fields.append(SkillField(name=fname, type=ftype, description=fdesc))

    return Skill(
        name=name,
        description=description,
        keywords=keywords,
        tools=tools,
        system_prompt=system_prompt,
        output_fields=fields,
    )


def load_skills(skills_dir: Path | str = SKILLS_DIR) -> dict[str, Skill]:
    """Load every ``*.json`` skill in a directory. Raises SkillError on the
    first bad file — a broken skill must not silently ship."""
    directory = Path(skills_dir)
    if not directory.is_dir():
        raise SkillError(f"skills directory not found: {directory}")
    skills: dict[str, Skill] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            raise SkillError(f"{path.name}: not valid JSON: {e}") from e
        if not isinstance(data, dict):
            raise SkillError(f"{path.name}: skill file must be a JSON object")
        skill = parse_skill(data, path.name)
        if skill.name != path.stem:
            raise SkillError(
                f"{path.name}: skill name '{skill.name}' must match file name '{path.stem}'"
            )
        if skill.name in skills:
            raise SkillError(f"duplicate skill name: {skill.name}")
        skills[skill.name] = skill
    if not skills:
        raise SkillError(f"no skills found in {directory}")
    return skills


def allowed_tools(name: str, registry: dict[str, Skill] | None = None,
                  ) -> frozenset[str] | None:
    """The tool allowlist for one skill (G32, v2): the tools its JSON
    declares. Enforced in code by ``tools.run_tool`` — a run under this
    skill may use ONLY these tools, so a browser-agent run can use the
    network but never the shell, whatever the model reply or a poisoned
    page says. Returns None for an unknown skill name, so the caller
    refuses rather than guessing. ``casual-chat`` declares no tools at
    all, so a greeting run may not touch any tool."""
    reg = registry if registry is not None else load_skills()
    skill = reg.get(name)
    if skill is None:
        return None
    return frozenset(skill.tools)


# Router hardening (Dec 2026). Keywords match as WHOLE words (a hyphen or
# underscore joins a word, so "aurem-loop-fix" is not "fix"; "hi" is not
# inside "this"/"with"), with a plain English suffix allowed ("fixed",
# "errors"). A zero-tool skill (casual-chat / human-talk) is only chosen
# for a message that is plainly conversation: no file path, URL or
# filename, and for casual-chat a short message. A real task that merely
# says "hello" or "this" must reach a skill that has tools.
_WORD = r"[\w-]"
_SUFFIX = r"(?:s|es|ed|ing)?"
_TASK_TOKEN_RE = re.compile(
    r"(?:[A-Za-z]:\\|\\|/\w)"            # C:\ , \ , /word  (a path)
    r"|://"                                 # a URL
    r"|\b[\w-]{1,64}\.[A-Za-z][A-Za-z0-9]{1,5}\b",  # a filename or domain
)
_CASUAL_MAX_WORDS = 6
# Routing only needs the head of a message; capping bounds the work an
# attacker-sized paste can cost (the regexes are also bounded).
_ROUTE_MAX_CHARS = 20000


def _keyword_hit(kw: str, text: str) -> bool:
    kw = kw.lower().strip()
    if not kw:
        return False
    tail = _SUFFIX if re.fullmatch(r"[a-z]+", kw) else ""
    return re.search(
        rf"(?<!{_WORD}){re.escape(kw)}{tail}(?!{_WORD})", text) is not None


def _looks_like_task(text: str) -> bool:
    return _TASK_TOKEN_RE.search(text) is not None


def match_skill(
    message: str, skills: dict[str, Skill], explicit: str | None = None
) -> Skill:
    """Pick one skill for a request.

    An explicit skill name wins (unknown names fall back, never crash).
    Otherwise the skill whose keywords match the message most wins;
    ties go to the earlier skill in the starter-pack order. No match
    at all falls back to general-assistant. A zero-tool skill never
    wins a message that carries a path, URL or filename (or, for
    casual-chat, a long message): those go to general-assistant.
    """
    fallback = skills.get(FALLBACK_SKILL)
    if explicit:
        chosen = skills.get(explicit)
        if chosen is not None:
            return chosen
    message = (message or "")[:_ROUTE_MAX_CHARS]
    text = message.lower()
    # Phase 11: a clear web task or note goes where it belongs before
    # the keyword scorer can send it the wrong way round.
    forced = intent_rules.route_override(message)
    if forced and forced in skills:
        return skills[forced]
    best: Skill | None = None
    best_score = 0
    scores: dict[str, int] = {}
    task_like = _looks_like_task(message or "")
    n_words = len(text.split())
    for name in STARTER_SKILLS:
        skill = skills.get(name)
        if skill is None:
            continue
        if not skill.tools:
            if task_like:
                continue
            if name == "casual-chat" and n_words > _CASUAL_MAX_WORDS:
                continue
        score = sum(1 for kw in skill.keywords if _keyword_hit(kw, text))
        scores[name] = score
        if score > best_score:
            best, best_score = skill, score
    # D-5 tie-break: a "do it on the web" request that also matches
    # research-public-web ("look up", "find out") is a browser task,
    # not research — prefer browser-agent when an action verb is
    # present and browser-agent scored at all. "buy" never routes
    # here: the browser-agent prompt refuses purchases.
    if (best is not None and best.name == "research-public-web"
            and scores.get("browser-agent", 0) > 0
            and any(v in text for v in BROWSER_ACTION_VERBS)):
        best = skills["browser-agent"]
    # Phase 11b: a file/folder request is never a browser job, even
    # when a loose keyword ("show me") scored for browser-agent.
    if (best is not None and best.name == "browser-agent"
            and (intent_rules.is_file_task(message)
                 or intent_rules.is_code_or_repo_task(message))
            and fallback is not None):
        # Repo/code scan shell + GitHub tools ka kaam hai; browser
        # skill ke paas shell hi nahi, isliye wahan bhejna S1 wala
        # jhootha "tools nahi" banata tha.
        return fallback
    if best is not None:
        return best
    if fallback is not None:
        return fallback
    # Last resort: first skill in starter order, or any skill at all.
    for name in STARTER_SKILLS:
        if name in skills:
            return skills[name]
    return next(iter(skills.values()))


def structured_instruction(skill: Skill) -> str:
    """The instruction that asks the model for this skill's structured
    output — appended to the system prompt for the request."""
    lines = [
        ("Return your final answer as ONE JSON object, and nothing else "
        "outside it, with exactly these fields:"),
    ]
    for f in skill.output_fields:
        lines.append(f'- "{f.name}" ({f.type}): {f.description}')
    lines.append(
        "If a field does not apply, use an empty string or an empty list. "
        "Do not add other fields."
    )
    return "\n".join(lines)


def _type_ok(value, ftype: str) -> bool:
    if ftype == "string":
        return isinstance(value, str)
    if ftype == "array":
        return isinstance(value, list)
    if ftype == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if ftype == "boolean":
        return isinstance(value, bool)
    return False


def _find_json_object(text: str) -> str | None:
    """Find the first {...} block in text, honouring nested braces and
    quoted strings. Returns None when the braces never balance."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None


def parse_structured(reply: str, skill: Skill) -> dict | None:
    """Parse the model's reply into the skill's structured output.

    Accepts the whole reply as JSON, or one JSON object embedded in
    prose. Returns None when the reply is not valid JSON for this
    skill — the plain-text reply still stands, the turn does not fail.
    """
    text = (reply or "").strip()
    if not text:
        return None
    candidate = None
    try:
        candidate = json.loads(text)
    except (ValueError, TypeError):
        raw = _find_json_object(text)
        if raw is None:
            return None
        try:
            candidate = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(candidate, dict):
        return None
    out: dict = {}
    for f in skill.output_fields:
        if f.name not in candidate:
            return None
        value = candidate[f.name]
        if not _type_ok(value, f.type):
            return None
        out[f.name] = value
    return out
