"""F3 channel separation — meta/footer ke do channel (Truth Pack).

User-visible whitelist sirf teen cheezein hain: timing, what ran,
source card. Baaki meta internal-only hai — checked:... line,
strike/artifact internals, debug, capability-audit — ye reply body
me kabhi nahi jata; audit/debug log me jata hai, jahan se baad me
trace ho sake ki guard ne kya dekha tha.

Reply pipeline ke final boundary par split_internal_lines body se
internal lines nikaal kar alag deta hai; caller (agent.run_chat)
unhe audit me likhta hai. Structured result envelope me sirf
whitelist meta (meta_envelope) jata hai — internal meta envelope
me bhi nahi, sirf audit me.
"""

import re

# User-visible whitelist: timing, what ran, source card. Result
# envelope ke ye keys UI card/footer me dikh sakte hain.
USER_VISIBLE_META_KEYS = frozenset({
    "timing", "timing_ms", "total_ms", "ttft_ms",
    "what_ran", "actions",
    "source_card", "sources", "citations", "web_sources",
})

# Internal-only: body me bhi nahi, envelope me bhi nahi — audit only.
INTERNAL_ONLY_META_KEYS = frozenset({
    "checked_line", "capability_check", "capability_audit",
    "debug", "strike", "strikes", "artifact", "artifact_internals",
    "trace", "reasoning", "thinking", "internal",
})


def classify_meta(key) -> str:
    """'user_visible' sirf whitelist par; baaki sab internal_only.

    Unknown key default internal hai — naya meta tab tak bahar nahi
    jata jab tak whitelist me naam se na aaye.
    """
    return ("user_visible"
            if str(key or "").strip().lower() in USER_VISIBLE_META_KEYS
            else "internal_only")


def meta_envelope(*, timing_ms=None, what_ran=None, sources=None) -> dict:
    """Result ke saath jaane wala structured meta — whitelist only."""
    return {
        "timing_ms": timing_ms,
        "what_ran": [str(t) for t in (what_ran or []) if str(t).strip()],
        "sources": list(sources or []),
    }


# Whitelist footer lines body me reh sakti hain (timing / what ran /
# source card) — internal pattern se pehle ye check hota hai.
_WHITELIST_LINE_RE = re.compile(
    r"(?i)^[ \t]*(?:[-*#>]+[ \t]*)?"
    r"(?:⏱|timing[ \t]*:|time[ \t]*:[ \t]*[\d.]|what ran[ \t]*:|"
    r"sources?[ \t]*:)")

_CAPABILITY_NAMES = r"(?:shell|browser|github(?:-mcp)?|vision|tools?)"
# checked: shell ✓, browser ✗ ... — capability audit wali line.
# Sirf "Checked:" se shuru prose ("Checked: ye point sahi hai")
# nahi kat-ti: checkmark ya capability-naamo ki list chahiye.
_CHECKED_LINE_RE = re.compile(
    r"(?i)^[ \t]*(?:[-*#>]+[ \t]*)?checked[ \t]*:[ \t]*"
    r"(?:.*[✓✗]|" + _CAPABILITY_NAMES + r"\b[^.\n]*,"
    r"[^.\n]*\b" + _CAPABILITY_NAMES + r"\b.*)$")
# Inline tail: "...ability nahi hai. checked: shell ✓, vision ✓"
_CHECKED_TAIL_RE = re.compile(
    r"(?i)[ \t]+checked[ \t]*:[ \t]*[^.\n]*[✓✗][^.\n]*$")
_INTERNAL_LABEL_RE = re.compile(
    r"(?i)^[ \t]*(?:[-*#>]+[ \t]*)?\[?"
    r"(?:debug|capability[-_ ]?audit|capability[-_ ]?check|"
    r"strikes?|artifact(?:[-_ ]?internals?)?|audit|internal|trace)"
    r"[ \t]*[:=\]]")


def _is_internal_line(line: str) -> bool:
    if _WHITELIST_LINE_RE.match(line):
        return False
    return bool(_CHECKED_LINE_RE.match(line)
                or _INTERNAL_LABEL_RE.match(line))


def split_internal_lines(reply):
    """(clean_body, internal_lines) — internal lines body se bahar.

    Fenced code kabhi nahi kat-ta (user ka manga code content hai,
    meta nahi). Prose ke beech "checked/debug" shabd bhi nahi
    kat-te — sirf label-wali meta lines aur checked-line tail.
    """
    if not isinstance(reply, str) or not reply:
        return "", []
    kept: list[str] = []
    internal: list[str] = []
    in_fence = False
    for line in reply.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            kept.append(line)
            continue
        if in_fence:
            kept.append(line)
            continue
        if _is_internal_line(line):
            internal.append(line.strip())
            continue
        tail = _CHECKED_TAIL_RE.search(line)
        if tail and not _WHITELIST_LINE_RE.match(line):
            internal.append(line[tail.start():].strip())
            line = line[:tail.start()].rstrip()
            if not line:
                continue
        kept.append(line)
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return body, internal
