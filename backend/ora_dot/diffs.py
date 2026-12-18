"""Unified diffs for approval cards (spec 19 — diff / edit review).

Pure functions, no database access: given the old text of a file and
the new text Dot wants to write, produce the unified diff the user
approves. The card shows the +/− summary line; the full diff sits
behind Details; the decided card keeps the diff as its receipt.

Caps keep a huge file from blowing up the approval payload: at most
``MAX_DIFF_LINES`` diff lines and ``MAX_DIFF_CHARS`` characters are
kept, with a ``truncated`` flag and the total line count so the card
can say so honestly ("… 340 more lines") instead of silently cutting.
"""

import difflib

MAX_DIFF_LINES = 120
MAX_DIFF_CHARS = 20_000


def summarize(old: str | None, new: str) -> dict:
    """Count added / removed lines between old and new text.

    ``old`` is None for a file that does not exist yet — every line
    is an addition. Identical texts give 0 / 0.
    """
    old_lines = (old or "").splitlines()
    new_lines = new.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    added = removed = 0
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in ("insert", "replace"):
            added += j2 - j1
        if tag in ("delete", "replace"):
            removed += _i2 - _i1
    return {"added": added, "removed": removed}


def unified_diff(old: str | None, new: str, path: str,
                 max_lines: int = MAX_DIFF_LINES,
                 max_chars: int = MAX_DIFF_CHARS) -> dict | None:
    """A unified diff of old → new, or None when nothing changes.

    Returns {"text", "added", "removed", "truncated", "total_lines"}.
    ``text`` is the capped diff body (--- / +++ headers included);
    ``total_lines`` is the full line count before capping, so the
    card can report how much was hidden.
    """
    old_text = old or ""
    if old_text == new:
        return None
    old_lines = old_text.splitlines(True)
    new_lines = new.splitlines(True)
    lines = list(difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{path}", tofile=f"b/{path}",
        lineterm="",
    ))
    counts = summarize(old, new)
    total_lines = len(lines)
    truncated = False
    if total_lines > max_lines:
        lines = lines[:max_lines]
        truncated = True
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    return {
        "text": text,
        "added": counts["added"],
        "removed": counts["removed"],
        "truncated": truncated,
        "total_lines": total_lines,
    }


def diff_summary_line(diff: dict | None, path: str) -> str:
    """The card's mini-diff line: "+12 −3 notes.txt", or "" with no diff."""
    if not diff:
        return ""
    return f"+{diff['added']} −{diff['removed']} {path}"
