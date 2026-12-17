"""Phase 11 — deterministic router rules that sit beside the keyword
scorer in ``skills.match_skill``.

Everything here is plain code, no model call:

* ``web_route`` / ``note_route``: a clear web task goes to the browser
  skill, a clear note goes to the notes skill — never the wrong way
  round (a local file or folder never goes to the browser; a web task
  never goes to a file / notes / calendar skill).
* ``ambiguous_question``: "wo kholo" with nothing to point at gets ONE
  short question, in the user's language, and no model call.
* ``required_tool``: "list karo" / "scan karo" must run a tool. The
  agent runs ``list_dir`` itself when the model only talked.

Inputs are capped, regexes are bounded: a pasted wall of text costs
the same as a short message.
"""

from __future__ import annotations

import re
from pathlib import Path

_MAX = 4000

# Real web TLDs only. A filename extension (.py, .pdf, .md ...) is never
# a domain, so "main.py kholo" stays a local file task.
_TLDS = ("com|org|net|io|dev|in|co|ai|app|gov|edu|pk|uk|ca|us|info|me|tv|xyz")
_URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"']{2,}")
_DOMAIN_RE = re.compile(
    rf"(?i)(?<![\w@/\\.-])(?:[a-z0-9-]{{1,63}}\.)+(?:{_TLDS})(?![\w-])"
    r"(?!\.\w)")
# A local path: drive path, UNC / backslash path, ~/x, or /a/b.
_LOCAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\|\\\\|~[/\\]|(?<![\w:/])/[\w.-]+/)")

_WEB_VERBS = re.compile(
    r"(?i)\b(?:open|visit|go|goto|browse|check|read|see|look|kholo|khol|"
    r"kholna|dekho|dekh|padho|pado|jao|jaao|jaake|jakar|dikhao|"
    r"search|find|dhundo|dhoondo|khojo|dhundh)\b")
_SEARCH_VERBS = re.compile(
    r"(?i)\b(?:search|find|look|lookup|dhundo|dhoondo|dhundh|dhundna|"
    r"khojo|khoj|check|dekho|dekh|jaake|jakar|jao|browse|padho)\b")
_WEB_PLACES = re.compile(
    r"(?i)\b(?:google|ddg|duckduckgo|bing|brave|amazon|youtube|wikipedia|"
    r"internet|web|online|website|browser)\b")
_NOTE_RE = re.compile(r"(?i)\bnotes?\b(?!\.\w)")
_CALENDAR_RE = re.compile(r"(?i)\b(?:calendar|schedule|event|invite)\b")
_FILENAME_RE = re.compile(r"\b[\w-]{1,64}\.[A-Za-z][A-Za-z0-9]{1,5}\b")


def _clip(message: str | None) -> str:
    return (message or "")[:_MAX]


def has_web_target(message: str) -> bool:
    """A URL, www. address, or bare domain on a real web TLD."""
    text = _clip(message)
    return bool(_URL_RE.search(text) or _DOMAIN_RE.search(text))


def has_local_target(message: str) -> bool:
    """A local path, or a filename that is not a web address."""
    text = _clip(message)
    if _LOCAL_PATH_RE.search(text):
        return True
    for m in _FILENAME_RE.finditer(text):
        if not _DOMAIN_RE.fullmatch(m.group(0)):
            return True
    return False


def web_route(message: str) -> str | None:
    """"browser-agent" for a clear web task, else None."""
    text = _clip(message)
    if not text.strip():
        return None
    web = has_web_target(text)
    if has_local_target(text) and not web:
        return None
    if web and _WEB_VERBS.search(text):
        return "browser-agent"
    if _WEB_PLACES.search(text) and _SEARCH_VERBS.search(text):
        return "browser-agent"
    return None


def note_route(message: str) -> str | None:
    """"notes-organize" for a note request that is not about the
    calendar and not about a file called notes.<ext>."""
    text = _clip(message)
    if not _NOTE_RE.search(text) or _CALENDAR_RE.search(text):
        return None
    if has_local_target(text) or has_web_target(text):
        return None
    return "notes-organize"


_FILE_WORDS = re.compile(
    r"(?i)\b(?:files?|folders?|directory|directories|path)\b")


def is_file_task(message: str) -> bool:
    """A request about a local file or folder: it names a file, folder
    or path, or has a local target, and no web address. Such a
    request is for the file tools — never for the browser."""
    text = _clip(message)
    if has_web_target(text):
        return False
    return bool(_FILE_WORDS.search(text) or has_local_target(text))


_CODE_REPO_RE = re.compile(
    r"(?i)\b(?:repo|repository|codebase)\b[^.\n]{0,80}"
    r"\b(?:scan|check|review|audit|clone|read|dekho|padho|samjho)\b"
    r"|\b(?:scan|check|review|audit|clone)\b[^.\n]{0,80}"
    r"\b(?:repo|repository|codebase|github|gitlab)\b"
    r"|\b(?:github|gitlab)\b[^.\n]{0,80}"
    r"\b(?:repo|code|clone|scan|commit|branch|pull request)\b")
_EXPLICIT_BROWSER_RE = re.compile(
    r"(?i)\b(?:browser|website|web page|webpage|login|sign in)\b")


def is_code_or_repo_task(message: str) -> bool:
    """Repo/code kaam shell + GitHub tools ka hai, Browser Agent ka
    nahi (Teji S1, 2026-12-16). GitHub URL scan/clone bhi code task
    hai; sirf saaf browser/login/website ask web task banta hai."""
    text = _clip(message)
    if is_file_task(text):
        return True
    if not _CODE_REPO_RE.search(text):
        return False
    return not _EXPLICIT_BROWSER_RE.search(text)


def route_override(message: str) -> str | None:
    if is_code_or_repo_task(message):
        return None
    return web_route(message) or note_route(message)


# ---- pasted-text review -------------------------------------------------------
# Dec 15 live turn: a pasted spec with "review this" took 209s to the
# first visible token — the model searched past chats and the web
# (both empty) before answering from the paste it already had. A long
# message whose head or tail asks to review / check / explain THIS
# text is answered from the pasted text itself: the agent strips
# web_search + search_chats for that turn. An explicit web ask in the
# head/tail wins — a search turn stays a search turn.

_PASTE_MIN_CHARS = 1000
_PASTE_EDGE_CHARS = 600
_PASTE_REVIEW_RE = re.compile(
    r"(?i)\b(?:review|check|explain|summari[sz]e|analy[sz]e|audit|"
    r"critique|samjhao|samjha)\b[^.\n]{0,60}"
    r"\b(?:this|it|ye|yeh|isko|isey|below|above|following|pasted)\b"
    r"|\b(?:review|check|explain|summari[sz]e|analy[sz]e|audit)\s+"
    r"(?:this|it|the\s+(?:spec|plan|text|document|doc|paste))\b"
    r"|\b(?:ye|yeh|isko)\b[^.\n]{0,40}"
    r"\b(?:check|review|sahi|samjhao|dekho|batao)\b"
    r"|\bwhat\s+do\s+you\s+think\s+(?:of\s+)?(?:this|it)\b"
    r"|\bis\s+(?:this|it)\s+(?:correct|right|good|ok|sahi)\b")
_PASTE_WEB_ASK_RE = re.compile(
    r"(?i)\b(?:search|google|look\s*up|browse)\b[^.\n]{0,40}"
    r"\b(?:web|online|internet|google)\b"
    r"|\b(?:web|online|internet)\b[^.\n]{0,40}"
    r"\b(?:search|check|look|find)\b"
    r"|\blatest\b[^.\n]{0,30}\b(?:news|price|weather|score)\b")


def pasted_text_review(message: str | None) -> bool:
    """True for a long pasted text with a review/check/explain-this
    ask in its head or tail, and no explicit web ask there. Short
    messages are never pastes; a long text with no such ask (a log
    dump, a story) is not a review turn either."""
    text = message or ""
    if len(text) < _PASTE_MIN_CHARS:
        return False
    edges = text[:_PASTE_EDGE_CHARS] + "\n" + text[-_PASTE_EDGE_CHARS:]
    if _PASTE_WEB_ASK_RE.search(edges):
        return False
    return bool(_PASTE_REVIEW_RE.search(edges))


# ---- ambiguity ---------------------------------------------------------------

_PRONOUNS = frozenset(
    ["wo", "woh", "vo", "usko", "isko", "use", "isse", "usse", "that", "this", "it", "ye", "yeh", "yah"])
_VAGUE_VERBS = frozenset(
    ["kholo", "khol", "dekho", "dekh", "bhejo", "bhej", "delete", "hatao", "hata", "karo", "kar", "open", "show", "send", "do", "run", "chalao", "padho", "read"])
_PARTICLES = frozenset(["ko", "se", "par", "pe", "do", "dena", "na", "please", "plz"])
_HINGLISH = re.compile(
    r"(?i)\b(?:kholo|khol|dekho|karo|kar|bhejo|hatao|wo|woh|vo|usko|isko|"
    r"ye|yeh|padho|chalao|dena|do)\b")
_HAS_THING = re.compile(
    r"(?i)(?:https?://|\.[a-z0-9]{1,5}\b|[A-Za-z]:\\|[~/\\]|\bfile\b|"
    r"\bfolder\b|\bapp\b|\bchrome\b|\bwebsite\b|\bpage\b|\blink\b)")


def ambiguous_question(message: str, prev_assistant: str = "") -> str | None:
    """One short question for a message that points at nothing ("wo
    kholo", "open that") when the last reply gave nothing to point at.
    None for anything with a concrete target, or a clear request."""
    text = _clip(message).strip()
    words = re.findall(r"[\w.]+", text.lower())
    if not words or len(words) > 4:
        return None
    if not (set(words) <= _PRONOUNS | _VAGUE_VERBS | _PARTICLES):
        return None
    if not (set(words) & _PRONOUNS) or not (set(words) & _VAGUE_VERBS):
        return None
    if _HAS_THING.search(text):
        return None
    if _HAS_THING.search(_clip(prev_assistant)[:3000]):
        return None
    if _HINGLISH.search(text):
        return "Kaunsi cheez? File, folder ya link ka naam bata do."
    return "Which one? Tell me the file, folder or link."


# ---- list / scan must run a tool ------------------------------------------------

_LIST_VERB = re.compile(r"(?i)\b(?:list|scan|ls|dir)\b")
# "show / dikhao" only counts when it asks for MANY files or a folder;
# "show me that file" is a read, not a listing.
_SHOW_VERB = re.compile(r"(?i)\b(?:dikhao|dikha|show)\b")
_SHOW_SUBJECT = re.compile(
    r"(?i)\b(?:files|folders?|directory|directories|downloads?|desktop|"
    r"documents)\b|[A-Za-z]:\\|~[/\\]")
_LIST_SUBJECT = re.compile(
    r"(?i)\b(?:files?|folders?|directory|directories|downloads?|desktop|"
    r"documents?|workdir)\b|[A-Za-z]:\\|~[/\\]")
_NOT_LIST = re.compile(
    r"(?i)\b(?:list\s+of|baare\s+mein|about|calendar|notes?|movies?|"
    r"tasks?|todo)\b")
_WIN_PATH = re.compile(
    r"[\"']([A-Za-z]:\\[^\"'<>|?*\r\n]+)[\"']|([A-Za-z]:\\[^\s\"'<>|?*]*)")
_HOME_PATH = re.compile(r"~[/\\][^\s\"'<>|?*]*")
_ABS_PATH = re.compile(r"(?<![\w:/])/[\w.-]+(?:/[\w.-]+)*")
_KNOWN_DIRS = ("downloads", "desktop", "documents")


def _tidy(p: str) -> str:
    return p.rstrip(" .,;:!?)")


def required_tool(message: str, settings) -> tuple[str, dict] | None:
    """("list_dir", {"path": ...}) when the user asked to list / scan
    a folder, else None. The path is the user's own words; the tool's
    guard decides if it may be read."""
    text = _clip(message)
    if not text.strip() or has_web_target(text):
        return None
    if _LIST_VERB.search(text):
        if not _LIST_SUBJECT.search(text):
            return None
    elif not (_SHOW_VERB.search(text) and _SHOW_SUBJECT.search(text)):
        return None
    if _NOT_LIST.search(text) and not _LOCAL_PATH_RE.search(text):
        return None
    m = _WIN_PATH.search(text)
    if m:
        return "list_dir", {"path": _tidy(m.group(1) or m.group(2))}
    m = _HOME_PATH.search(text)
    if m:
        return "list_dir", {"path": _tidy(m.group(0))}
    m = _ABS_PATH.search(text)
    if m:
        return "list_dir", {"path": _tidy(m.group(0))}
    low = text.lower()
    for name in _KNOWN_DIRS:
        if re.search(rf"\b{name}\b", low):
            return "list_dir", {"path": str(Path.home() / name.capitalize())}
    return "list_dir", {"path": str(settings.workdir)}
