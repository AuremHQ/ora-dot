"""Browser snapshot v2: a short, numbered list of what can be clicked
or typed into on the open page, e.g. ``[12] input "Search"``.

The model reads this instead of the whole page text, then (Phase 5)
acts by NUMBER. Two promises live here:

* a hard size cap (4000 tokens, estimated as chars/4), so one
  snapshot can never flood the prompt, and
* a stale number is refused: when the page changed since the
  snapshot, a number may now point at a different element, so the
  caller must take a new snapshot first.

Pure functions only; the page scan itself runs in browser_worker.py.
"""
from __future__ import annotations

SNAPSHOT_TOKEN_CAP = 4000
_LABEL_MAX = 80
_HREF_MAX = 80

STALE_MESSAGE = ("The page changed since the last snapshot, so this "
                 "number may point at something else. Take a new "
                 "browser_snapshot and use the new number.")


def est_tokens(text: str) -> int:
    """Rough token estimate (chars / 4, rounded up). The real
    tokenizer is model-specific; this errs on the safe side."""
    return (len(text) + 3) // 4


def _clip(value: object, limit: int) -> str:
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def element_line(el: dict) -> str:
    """One line for one element: ``[n] role "label" -> href``."""
    n = int(el.get("n", 0))
    role = _clip(el.get("role") or el.get("tag") or "element", 20)
    label = _clip(el.get("label"), _LABEL_MAX)
    line = f'[{n}] {role}'
    if label:
        line += f' "{label}"'
    kind = _clip(el.get("type"), 20)
    if kind and kind not in ("text", "submit", "button"):
        line += f" ({kind})"
    href = _clip(el.get("href"), _HREF_MAX)
    if href:
        line += f" -> {href}"
    return line


def format_snapshot(url: str, title: str, snap_id: str, elements: list,
                    cap_tokens: int = SNAPSHOT_TOKEN_CAP) -> dict:
    """Build the snapshot text, never above ``cap_tokens``.

    Returns ``{"text", "shown", "total", "truncated", "tokens"}``.
    Elements are kept in page order; when the cap is hit the rest is
    dropped and the text says how many were left out."""
    cap_tokens = max(50, int(cap_tokens))
    head = (f"Page: {_clip(title, 100) or '(no title)'} | "
            f"{_clip(url, 200)} | snapshot {snap_id}")
    total = len(elements)
    lines: list[str] = []
    used = est_tokens(head) + 1
    reserve = 30  # room for the "left out" footer
    for el in elements:
        line = element_line(el)
        cost = est_tokens(line) + 1
        if used + cost + reserve > cap_tokens:
            break
        lines.append(line)
        used += cost
    shown = len(lines)
    truncated = shown < total
    parts = [head, *lines]
    if truncated:
        parts.append(f"...{total - shown} more elements left out "
                     f"(size cap)")
    elif not lines:
        parts.append("(no clickable or typeable elements found)")
    text = "\n".join(parts)
    return {"text": text, "shown": shown, "total": total,
            "truncated": truncated, "tokens": est_tokens(text)}


def check_ref(snap: dict | None, n: object, snap_id: object,
              current_url: str, live_signature: str | None) -> str | None:
    """None when the number is still safe to use, else why not.

    ``snap`` is what the worker remembered at the last snapshot:
    ``{"id", "url", "refs": {n: signature}}``. ``live_signature`` is
    the signature of the element that carries that number in the page
    right now (None when it is gone)."""
    if not snap:
        return "No snapshot yet. Take a browser_snapshot first."
    try:
        num = int(n)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return "The element number must be a whole number."
    if snap_id is not None and str(snap_id) != str(snap.get("id")):
        return STALE_MESSAGE
    if current_url != snap.get("url"):
        return STALE_MESSAGE
    refs = snap.get("refs") or {}
    expected = refs.get(num, refs.get(str(num)))
    if expected is None:
        return f"There is no element [{num}] in the last snapshot."
    if live_signature is None or live_signature != expected:
        return STALE_MESSAGE
    return None
