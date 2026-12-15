"""Phase 6: page truth. Small pure helpers the browser worker and the
claim guard share, so "the page is empty", "which tab is the page" and
"what to do with a pop-up" are decided in one tested place.
"""
from __future__ import annotations

MIN_READABLE_CHARS = 40

# A question pop-up is never answered "yes" for the user: a confirm may
# be "Delete everything?". Only a plain alert (no choice to make) is
# accepted, so it cannot freeze the page.
_ACCEPT = {"alert"}


def is_empty_page(text: object) -> bool:
    """True when a page has (almost) no readable text: a blank screen,
    a spinner, or a JavaScript app that has not rendered."""
    return len(" ".join(str(text or "").split())) < MIN_READABLE_CHARS


def pick_page(pages: list, current: object, known: set):
    """The tab to drive. A tab that appeared since we last looked wins
    (target=_blank, window.open, or one the user opened); if the current
    tab is closed, fall back to the newest open one. None when no tab is
    open."""
    open_pages = [p for p in pages if not p.is_closed()]
    if not open_pages:
        return None
    fresh = [p for p in open_pages if id(p) not in known]
    if fresh:
        return fresh[-1]
    if current is not None and not current.is_closed():
        return current
    return open_pages[-1]


def dialog_action(kind: str) -> str:
    """'accept' or 'dismiss' for a JavaScript dialog type."""
    return "accept" if str(kind) in _ACCEPT else "dismiss"


def dialog_note(kind: str, message: object) -> dict:
    """What the chat is told about a pop-up that was handled."""
    return {"type": str(kind), "message": str(message or "")[:200],
            "handled": "accepted" if dialog_action(kind) == "accept"
            else "dismissed"}
