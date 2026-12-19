"""Tool-call trace lines (Part E Week 1, spec 18).

Every tool call the agent makes gets one quiet line under the
streaming reply — verb + target, never a JSON dump ("Reading
`invoice.pdf`…", "Running `dir Downloads`…"). When the turn is
done the lines collapse to a receipt. A failed call gets a red
tick and the plain error, plus Retry (the spec-8 card retries
the turn).

Sensitive args are NEVER shown: content, values, typed text and
passwords never reach a label, and anything that looks like a
secret (password/token/secret/key/Bearer …) is masked wherever it
appears. A shell command shows its program + masked remainder,
never a raw credential.
"""

import re

# Anything shaped like a secret is masked in every label, whatever
# field it came from — a path or a search query can carry one too.
_SECRET_RE = re.compile(
    r"(password|passwd|token|secret|api[-_ ]?key|bearer|auth)"
    r"\s*[:=]\s*\S+",
    re.IGNORECASE,
)
_MAX_TARGET = 80


def _clean(target) -> str:
    """One target for a label: a short string, secrets masked,
    truncated with an ellipsis. Never the raw value."""
    text = str(target or "").strip()
    text = _SECRET_RE.sub(r"\1=***", text)
    if len(text) > _MAX_TARGET:
        text = text[:_MAX_TARGET - 1].rstrip() + "…"
    return text


def _first_word(command: str) -> str:
    """The program of a shell command, secrets masked — the whole
    command line is never a label (it can carry a credential).
    A chain names every step's program (`cd → python → python`):
    showing only `cd` blamed the folder change when a later step
    failed (screenshot 2026-12-18 20:31)."""
    text = _clean(command)
    if not text.split():
        return "a command"
    steps = re.split(r"\s*(?:&&|\|\||[;|&])\s*", text)
    programs = [s.split()[0] for s in steps if s.split()]
    return " → ".join(programs[:4]) if programs else "a command"


def label_for(name: str, args: dict | None) -> str:
    """The quiet line for one tool call: verb + target, backticked.
    `args` is the model's raw arguments; only the target field is
    ever shown, never content, values or typed text."""
    a = args if isinstance(args, dict) else {}
    if name == "read_file":
        return f"Reading `{_clean(a.get('path'))}`"
    if name == "write_file":
        return f"Writing `{_clean(a.get('path'))}`"
    if name == "list_dir":
        return f"Listing `{_clean(a.get('path'))}`"
    if name == "remember":
        return f"Remembering `{_clean(a.get('key'))}`"
    if name == "search_documents":
        return f"Searching documents for `{_clean(a.get('query'))}`"
    if name == "save_document":
        return f"Saving `{_clean(a.get('title'))}`"
    if name == "search_notes":
        return f"Searching notes for `{_clean(a.get('query'))}`"
    if name == "save_note":
        return f"Saving note `{_clean(a.get('title'))}`"
    if name == "browser_open":
        return f"Opening `{_clean(a.get('url'))}`"
    if name == "browser_read":
        return "Reading the page"
    if name == "browser_click":
        return f"Clicking `{_clean(a.get('selector'))}`"
    if name == "browser_fill":
        return f"Filling in `{_clean(a.get('selector'))}`"
    if name == "browser_download":
        return f"Downloading `{_clean(a.get('url'))}`"
    if name == "browser_close":
        return "Closing the browser tab"
    if name == "media_banner":
        return f"Making a banner `{_clean(a.get('title'))}`"
    if name == "media_image_resize":
        return f"Resizing `{_clean(a.get('path'))}`"
    if name == "media_video_trim":
        return f"Trimming `{_clean(a.get('path'))}`"
    if name == "media_audio_trim":
        return f"Trimming audio `{_clean(a.get('path'))}`"
    if name == "shell":
        return f"Running `{_first_word(str(a.get('command') or ''))}`"
    if name == "delete_file":
        paths = a.get("paths") or ([a.get("path")] if a.get("path") else [])
        if len(paths) > 1:
            return f"Deleting {len(paths)} files"
        return f"Deleting `{_clean(paths[0] if paths else '')}`"
    if name == "gui_move":
        return "Moving the mouse"
    if name == "gui_click":
        return "Clicking on screen"
    if name == "gui_double_click":
        return "Double-clicking on screen"
    if name == "gui_scroll":
        return "Scrolling the screen"
    if name == "gui_type":
        return "Typing"
    if name == "gui_key":
        return f"Pressing `{_clean(a.get('keys'))}`"
    if name == "schedule_task":
        return f"Scheduling `{_clean(a.get('name'))}`"
    return f"Running `{_clean(name)}`"


def result_status(result) -> str:
    """done / failed / missing for a tool result. A file that does
    not exist yet is "missing" — a quiet fact with a next step, not
    a red failure (2026-12-18 comparator incident)."""
    if isinstance(result, dict) and result.get("missing"):
        return "missing"
    failed, _ = is_failure_result(result)
    return "failed" if failed else "done"


def is_failure_result(result) -> tuple[bool, str]:
    """(failed, plain error) for a tool result. run_tool returns
    {"ok": False, "error": ...} on failure; anything else counts
    as done. The error is truncated to one short line — the trace
    never dumps a result."""
    if not isinstance(result, dict):
        return False, ""
    if result.get("missing"):
        return False, str(result.get("error") or "")[:200]
    if result.get("ok") is False or result.get("error"):
        err = str(result.get("error") or "the tool reported a failure")
        return True, err[:200]
    return False, ""
