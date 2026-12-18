"""Reply-quality self-healing check (Teji 2026-12-16).

Sach jo is module ki wajah hai: gap detection (F0) sirf
ability-missing / mana pakadta tha. Model jab ek hi sentence
baar-baar dohrane lage (degeneration loop — Teji ki asli chat me
ek line 40+ baar aayi), to koi check use pakadta hi nahi tha,
isliye self-healing chup raha.

Ye check final-reply boundary par chalta hai (gap gate se pehle):
ek hi sentence/line 3+ baar repeat ho to loop kaat kar sentence
ek baar rakhta hai, aur info deta hai taaki caller audit me
'reply_quality' event likhe — aage se Dot khud pakdega.
"""
from __future__ import annotations

import re
from collections import Counter

_MIN_REPEATS = 3
_SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]+|\S[^\n]*")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _units(reply: str) -> list[str]:
    units = []
    for line in reply.split("\n"):
        for match in _SENTENCE_RE.findall(line):
            unit = match.strip()
            if len(unit) >= 12:  # chhoti lines ("Theek hai.") loop nahi
                units.append(unit)
    return units


def detect_repetition(reply: str):
    """Loop mila to {unit, count} warna None."""
    if not reply or len(reply) < 60:
        return None
    counts = Counter(_norm(u) for u in _units(reply))
    if not counts:
        return None
    unit, count = counts.most_common(1)[0]
    if count >= _MIN_REPEATS:
        return {"unit": unit, "count": count}
    return None


_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")
_DEV_MAP = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l", "क्ष": "ksh",
    "ज्ञ": "gy", "ा": "a", "ि": "i", "ी": "ee", "ु": "u",
    "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o",
    "ौ": "au", "ं": "n", "ः": "h", "ँ": "n", "्": "",
    "़": "", "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}


def clean_script_mix(reply: str):
    """Hinglish Roman reply me ghusa Devanagari sign/word saaf karo.

    S2 sample: "dikhawat" ke peeche Devanagari aa-sign chipak gaya
    tha. Asli Hindi (Devanagari-majority) reply untouched rehti hai;
    sirf Latin-majority reply ka isolated script-mix Roman hota hai.
    Returns (clean, {"fixed": n})."""
    text = reply or ""
    dev = _DEVANAGARI.findall(text)
    if not dev:
        return text, {"fixed": 0}
    latin = len(_LATIN.findall(text))
    if latin == 0 or len(dev) > max(12, latin * 0.3):
        return text, {"fixed": 0}
    fixed = 0
    out = []
    for ch in text:
        if ch in _DEV_MAP:
            out.append(_DEV_MAP[ch])
            fixed += 1
        elif _DEVANAGARI.match(ch):
            fixed += 1  # unknown sign drop, garble se behtar
        else:
            out.append(ch)
    return "".join(out), {"fixed": fixed}


# Raw directory dump guard (Teji 2026-12-17 18:21): model ne
# list_dir ka poora output (2567 items) reply me copy kar diya tha.
# Pattern: "path (N items):" ke baad filename tokens ki lambi kataar,
# ya bina header ke 60+ filename-like tokens ek saath.
_DUMP_HEADER_RE = re.compile(
    r"(?P<head>[^\n]{0,120}?\(\s*(?P<count>\d+)\s+items?\s*\)\s*:)"
    r"(?P<body>.*)", re.DOTALL)
_FILENAME_TOKEN_RE = re.compile(r"\S+\.[A-Za-z0-9]{1,8}\b|\S+/")


# Reply Guard v2 (Teji 2026-12-17 18:30): item cap 10, listing
# line cap 15, reply cap 40 lines, single line 500+ chars ->
# 200 + (+N chars), raw tool header/footer banned. Thresholds:
# <=10 inline, 11-50 summary+max5 examples, >50 summary+max3.
# User full list maange to paginate 20/message (house rule 14).
_ITEM_CAP = 10
_LINE_CAP = 15
_REPLY_CAP = 40
_LONG_LINE = 500
_LISTING_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S|^\S+\.[A-Za-z0-9]{1,8}\s*$")


def _summary(count: int) -> str:
    # English (Teji 2026-12-18 — ye bhi #351 me chhut gaya tha).
    return (f"There are {count} items — the full list is not in "
            f"chat; name what you need, or ask for the full list "
            f"and I will paginate it 20 at a time.")


def _split_fences(text: str):
    """[(is_fence, chunk, closed)]. Fenced copy content alag rakho:
    caps us par kabhi nahi (Teji screenshot 2026-12-17 19:14 —
    40-line cap ne Scanner prompt fence ke andar kaat diya tha)."""
    parts, buf, fence_len = [], [], 0
    for line in text.split("\n"):
        m = re.match(r"^\s*(`{3,})", line)
        if fence_len == 0 and m:
            if buf:
                parts.append((False, "\n".join(buf), True)); buf = []
            fence_len = len(m.group(1)); buf = [line]
        elif fence_len and m and len(m.group(1)) >= fence_len \
                and not line.strip().strip("`"):
            buf.append(line)
            parts.append((True, "\n".join(buf), True)); buf = []
            fence_len = 0
        else:
            buf.append(line)
    if buf:
        parts.append((bool(fence_len), "\n".join(buf),
                      fence_len == 0))
    return parts


_INLINE_FENCE_RE = re.compile(r"(`{3,})([A-Za-z][\w+-]*)?[ \t]*")


def normalize_inline_fences(text: str) -> str:
    """Fence apni line par (Teji video 2026-12-17 19:20).

    Model ne chunk prompt aise likha: '**CHUNK 1/3 (part 1)**
    ```markdown # SCANNER ...' aur band bhi line ke beech me
    '...timeouts. ``` **Chunk 2/3...**'. Fence line-start par
    nahi tha, isliye renderer ne box banaya hi nahi — poora
    prompt inline-code/plain wall ban gaya. Inline fence ko
    apni line par lao taaki chunk ek copy box bane. Chhota
    mention ('``` code ```') untouched rehta hai."""
    out, in_fence, opened_inline = [], False, False
    for line in (text or "").split("\n"):
        start = re.match(r"^\s*(`{3,})([A-Za-z][\w+-]*)?\s*$", line)
        if not in_fence:
            if re.match(r"^\s*`{3,}", line):
                in_fence, opened_inline = True, False
                out.append(line)
                continue
            m = _INLINE_FENCE_RE.search(line)
            if m and m.start() > 0 and line[:m.start()].strip():
                rest = line[m.end():]
                close = rest.find("```")
                if close >= 0 and len(rest[:close]) > 60:
                    out.append(line[:m.start()].rstrip())
                    out.append(m.group(1) + (m.group(2) or ""))
                    out.append(rest[:close].strip())
                    out.append("```")
                    suffix = rest[close + 3:].strip()
                    if suffix:
                        out.append(suffix)
                    continue
                if m.group(2) or len(rest) > 60:
                    out.append(line[:m.start()].rstrip())
                    out.append(m.group(1) + (m.group(2) or ""))
                    if rest.strip():
                        out.append(rest.strip())
                    in_fence, opened_inline = True, True
                    continue
            out.append(line)
        else:
            if start and not start.group(2):
                in_fence, opened_inline = False, False
                out.append(line)
            elif opened_inline and "```" in line:
                before, _f, after = line.partition("```")
                if before.strip():
                    out.append(before.rstrip())
                out.append("```")
                if after.strip():
                    out.append(after.strip())
                in_fence, opened_inline = False, False
            else:
                out.append(line)
    return "\n".join(out)


def _fence_is_raw_dump(chunk: str) -> bool:
    """Fence me lapeta raw filename dump phir bhi dump hai;
    copy-prompt (prose-majority) nahi."""
    tokens = _FILENAME_TOKEN_RE.findall(chunk)
    words = chunk.split()
    return len(tokens) >= 60 and words and \
        len(tokens) / len(words) > 0.6


def trim_raw_dump(reply: str):
    """(clean, trimmed_count). Dump segment -> summary line only.
    Fenced copy content verbatim; unclosed fence band karo."""
    text = normalize_inline_fences(reply or "")
    if "```" in text:
        out, trimmed = [], 0
        for is_fence, chunk, closed in _split_fences(text):
            if is_fence and not _fence_is_raw_dump(chunk):
                out.append(chunk if closed else chunk + "\n```")
            elif is_fence:
                clean, n = _trim_prose(chunk)
                out.append(clean); trimmed += n + 1
            else:
                clean, n = _trim_prose(chunk)
                out.append(clean); trimmed += n
        return "\n".join(out), trimmed
    return _trim_prose(text)


def _trim_prose(text: str):
    text = text or ""
    trimmed = 0
    m = _DUMP_HEADER_RE.search(text)
    if m and len(_FILENAME_TOKEN_RE.findall(m.group("body"))) >= 11:
        count = int(m.group("count"))
        # Raw header bhi banned: summary apne shabdon me.
        text = text[:m.start()] + _summary(count)
        trimmed += count
    tokens = _FILENAME_TOKEN_RE.findall(text)
    if len(tokens) >= 60 and len(text) > 2000:
        head = text.split("\n\n")[0].strip()
        if head and len(head) < 500:
            text = head + f"\n\n({_summary(len(tokens))})"
            trimmed += len(tokens)
    # Item block: ek line me 10 se zyada filename items.
    out_lines = []
    for line in text.split("\n"):
        items = _FILENAME_TOKEN_RE.findall(line)
        if len(items) > _ITEM_CAP and len(line) < _LONG_LINE:
            kept = ", ".join(items[:5])
            line = (f"{kept} … aur {len(items) - 5} items "
                    f"(total {len(items)})")
            trimmed += len(items) - 5
        # Single long line dump.
        if len(line) > _LONG_LINE:
            extra = len(line) - 200
            line = line[:200] + f"…(+{extra} chars)"
            trimmed += extra
        out_lines.append(line)
    text = "\n".join(out_lines)
    # Listing line cap: consecutive listing lines max 15.
    lines, run, kept_lines = text.split("\n"), 0, []
    for line in lines:
        if _LISTING_RE.match(line):
            run += 1
            if run == _LINE_CAP + 1:
                kept_lines.append("… aur items hain — summary "
                                  "chahiye to bolo, full list "
                                  "20-20 paginate kar dunga.")
                trimmed += 1
            if run > _LINE_CAP:
                trimmed += 1
                continue
        else:
            run = 0
        kept_lines.append(line)
    text = "\n".join(kept_lines)
    # Reply cap 40 lines.
    lines = text.split("\n")
    if len(lines) > _REPLY_CAP:
        trimmed += len(lines) - _REPLY_CAP
        text = "\n".join(lines[:_REPLY_CAP]) + (
            "\n…(reply lamba tha, kaat diya — detail chahiye to bolo)")
    return text, trimmed


def _is_dump(text: str) -> bool:
    _clean, count = trim_raw_dump(text or "")
    return count > 0


def finalize_streamed_reply(streamed: str, final: str) -> str:
    """Streaming jo dikha, final wahi (Teji video 2026-12-17 18:44).

    Har tool round ka content partial ko overwrite karta tha: pehle
    round ka readable jawab screen par dikha, agle round me model ne
    list_dir dump likha aur final reply wahi dump ban gaya — readable
    jawab gayab. Rule: final dump/empty ho aur streamed readable ho
    to streamed hi final hai (dump tail kaat kar). Normal final
    byte-for-byte untouched.
    """
    streamed = streamed or ""
    final = final or ""
    if _is_newline_collapse(streamed, final) and \
            len(streamed.splitlines()) >= 10:
        return trim_raw_dump(streamed)[0]
    if not final.strip() and streamed.strip():
        return trim_raw_dump(streamed)[0]
    if _is_dump(final) and len(streamed.strip()) >= 80:
        clean, _count = trim_raw_dump(streamed)
        if len(clean.strip()) >= 80 and not _is_dump(clean):
            return clean
    return final


# F6 PRESENTATION (truth pack, Teji 2026-12-17): Hinglish sawal par
# model English salesy closer chipka deta tha — "Need help with
# anything else? 🚀" — user ne manga hi nahi. House rule 16 prompt
# me mirror + no-unprompted-offer/emoji kehta hai; ye cleaner final
# boundary par trailing salesy ending deterministic kaat deta hai.
# Fenced copy content exempt (apply_reply_quality use alag rakhta
# hai). User khud emoji tone use kare to emoji rehta hai.
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
# Status badge emoji nahi hai — ✅/✔/✓ report ka hissa hai, rehta hai.
_BADGE_CHARS = "✅✔✓"


def _is_emoji(ch: str) -> bool:
    return ch not in _BADGE_CHARS and bool(_EMOJI_RE.match(ch))


def _strip_trailing_emoji(text: str) -> str:
    """Sirf aakhir ka emoji run kaato — beech ka content/badge nahi."""
    end = len(text)
    while end > 0 and (text[end - 1].isspace()
                       or _is_emoji(text[end - 1])):
        if text[end - 1].isspace() and not any(
                _is_emoji(c) for c in text[end:]):
            break  # trailing space hai, emoji nahi — chhodo
        end -= 1
    return text[:end].rstrip()
_SALESY_ENDING_RE = re.compile(
    r"^(?:"
    r"need help\b.*"
    r"|let me know if\b.*"
    r"|feel free to\b.*"
    r"|(?:is there )?anything else\b.*"
    r"|hope (?:this|that) helps\b.*"
    r"|(?:i'?m |i am )?(?:here|happy|glad) to help\b.*"
    r"|happy to help\b.*"
    r"|don'?t hesitate\b.*"
    r"|just (?:say|ask|let me know)\b.*"
    r"|aur kuch chahiye\b.*"
    r"|kuch aur chahiye\b.*"
    r"|koi aur (?:help|madad|kaam)\b.*"
    r"|(?:help|madad) chahiye ho to\b.*"
    r"|agar (?:kuch|koi) aur\b.*"
    r"|batao agar\b.*"
    r")$", re.IGNORECASE)


def clean_presentation_ending(reply: str, user_message: str = ""):
    """(clean, fixed_count). Sirf trailing salesy sentence(s) aur
    trailing emoji kaato — beech ka content, asli sawal, aur user
    ke emoji-tone wala jawab untouched. Poora reply hi salesy ho
    to khali kabhi mat karo."""
    text = (reply or "").rstrip()
    if not text:
        return text, 0
    user = user_message or ""
    if re.search(r"\b(offer|salesy|closer)\b", user, re.IGNORECASE):
        return text, 0  # user ne khud offer/closer manga hai
    user_emoji = any(_is_emoji(c) for c in user)
    fixed = 0
    while text:
        stripped = text.rstrip()
        if not user_emoji:
            no_emoji = _strip_trailing_emoji(stripped)
            # emoji ke peeche chhuta dangling space/punct saaf karo,
            # par asli sentence ka full stop rehne do
            if no_emoji != stripped:
                fixed += 1
                stripped = no_emoji
                text = stripped
                if not text:
                    break
        # aakhri sentence/line alag karo
        m = re.search(r"(?:^|(?<=[.!?])\s+|\n)([^\n.!?]+[.!?]?)$",
                      stripped)
        if not m:
            break
        last = m.group(1).strip()
        probe = _EMOJI_RE.sub("", last).strip(" .!?")
        if not _SALESY_ENDING_RE.match(probe):
            break
        cut = stripped[:m.start(1)].rstrip()
        if not cut:
            break  # poora reply yahi hai — khali mat karo
        text = cut
        fixed += 1
    if not text.strip():
        return _EMOJI_RE.sub("", reply or "").strip(), fixed
    return text, fixed


def apply_reply_quality(reply: str, user_message: str = ""):
    """(clean_reply, info_or_None). Normal reply untouched.
    Fenced copy content repetition/guard se bhi exempt — sirf
    bahar ki prose check hoti hai, fence verbatim rehta hai."""
    reply = normalize_inline_fences(reply or "")
    parts = _split_fences(reply) if "```" in reply else []
    if parts and not (len(parts) == 1 and not parts[0][0]):
        out, infos = [], []
        for is_fence, chunk, closed in parts:
            if is_fence and not _fence_is_raw_dump(chunk):
                out.append(chunk if closed else chunk + "\n```")
            else:
                clean, info = apply_reply_quality(chunk, user_message=user_message)
                out.append(clean)
                if info:
                    infos.append(info)
        if not infos:
            return "\n".join(out), None
        merged = dict(infos[0])
        merged["dump_trimmed"] = sum(
            i.get("dump_trimmed", 0) for i in infos)
        merged["presentation_fixed"] = sum(
            i.get("presentation_fixed", 0) for i in infos)
        return "\n".join(out), merged
    reply, dump_count = trim_raw_dump(reply or "")
    reply, script_info = clean_script_mix(reply)
    reply, presentation_fixed = clean_presentation_ending(
        reply, user_message=user_message)
    if dump_count:
        info = detect_repetition(reply)
        base = {"unit": "", "count": 0, "dump_trimmed": dump_count,
                "script_fixed": script_info["fixed"],
                "presentation_fixed": presentation_fixed}
        return reply, {**base, **(info or {})}
    info = detect_repetition(reply)
    if info is None:
        if script_info["fixed"] or presentation_fixed:
            return reply, {"unit": "", "count": 0,
                           "script_fixed": script_info["fixed"],
                           "presentation_fixed": presentation_fixed}
        return reply, None
    info = {**info, "script_fixed": script_info["fixed"],
            "presentation_fixed": presentation_fixed}
    # Line structure kabhi mat todo (asal flow FAIL link2):
    # purana " ".join(kept) saare newline kha gaya tha — stream
    # 71 lines, final 3052 chars ki ek line, aur ye cut lock ke
    # BAAD chalta hai isliye lock pakad hi nahi paya. Loop ki
    # copies line ke andar se kaato, lines apni jagah rahen.
    seen = False
    kept_lines: list[str] = []
    for line in reply.split("\n"):
        if info["unit"] not in _norm(line):
            kept_lines.append(line)
            continue
        parts = [p.strip() for p in
                 re.split(r"(?<=[.!?])\s+", line) if p.strip()]
        kept_parts = []
        for part in parts:
            if info["unit"] in _norm(part):
                if seen:
                    continue  # loop ki baaki copies kaat do
                seen = True
            kept_parts.append(part)
        if kept_parts:
            kept_lines.append(" ".join(kept_parts))
    clean = "\n".join(kept_lines).strip()
    if not clean:
        clean = reply.split(".")[0].strip() + "."
    return clean, info


# Reply Integrity Lock v1 (Teji 2026-12-17 18:55): persona first,
# STREAM == FINAL, finalize sirf COMMIT hai content badalna nahi,
# stale overwrite discard, tool raw output body me kabhi nahi.
# English (Teji 2026-12-18: all user-facing text English — ye line
# #351 conversion me chhut gayi thi). Purani Hinglish line bhi
# pehchani jati hai taaki saved draft se duplicate na bane.
_GUARD_LINE = ("guard: the final was replacing the draft — draft "
               "restored, noted in the bug report.")
_OLD_GUARD_LINE = ("guard: final replace ho raha tha — draft restore "
                   "kiya, bug report me likha.")


def _with_guard_line(draft: str) -> str:
    """Draft + guard line, sirf EK baar (Teji screenshot
    2026-12-18 11:19: note do baar duplicate dikha tha — draft me
    pehle se guard line thi aur commit ne dusri jod di). Purani
    guard lines (Hinglish/English, kitni bhi) hata kar English
    line ek baar lagti hai — double commit par bhi ek hi."""
    kept = [ln for ln in draft.splitlines()
            if ln.strip() not in (_GUARD_LINE, _OLD_GUARD_LINE)]
    return "\n".join(kept).rstrip() + "\n\n" + _GUARD_LINE


def _is_newline_collapse(streamed: str, final: str) -> bool:
    """Final ek lambi line, draft multi-line (asal flow FAIL
    link2: stream 71 lines, final 3052 chars 1 line). Prefix
    draft par startswith PASS de deta tha — collapse shape
    startswith se upar hai."""
    final = (final or "").strip()
    if len(final) <= _LONG_LINE or len(final.splitlines()) > 2:
        return False
    return (len((streamed or "").splitlines()) >= 10
            or final != (streamed or "").strip())


def _reflow_collapsed(final: str) -> str:
    """Draft na ho to collapsed 1-line ko sentence/numbered-item
    par tod kar lines banao — content kata nahi, padhne layak."""
    text = re.sub(r"\s+(?=\d+[.)]\s)", "\n", final.strip())
    text = re.sub(r"(?<=[.!?])\s+(?=[A-Z0-9#])", "\n", text)
    return text


def pre_send_check(persona_active: bool, streamed: str,
                   final: str) -> dict:
    """3-point check: persona, stream==final, raw artifact absent."""
    streamed = (streamed or "").strip()
    final = (final or "").strip()
    stream_ok = (not streamed or final == streamed
                 or final.startswith(streamed))
    if _is_newline_collapse(streamed, final):
        stream_ok = False
    checks = {
        "persona": bool(persona_active),
        "stream_eq_final": stream_ok,
        "no_raw_artifact": not _is_dump(final),
    }
    checks["pass"] = all(checks.values())
    return checks


def commit_reply(streamed: str, final: str,
                 persona_active: bool = True):
    """(committed, info). Final streamed ko replace kare (stale ya
    dump) to final DISCARD, draft hi final + guard line. Stream
    prefix ka continuation commit hota hai. Normal final exact."""
    streamed = normalize_inline_fences(streamed or "")
    final = normalize_inline_fences(final or "")
    checks = pre_send_check(persona_active, streamed, final)
    if _is_newline_collapse(streamed, final):
        # Final 1-line collapse: multi-line draft hi final hai.
        if len(streamed.splitlines()) >= 10:
            draft = trim_raw_dump(streamed)[0].rstrip()
            if len(draft.strip()) >= 80:
                return (_with_guard_line(draft),
                        {"violation": "newline_collapse",
                         "checks": checks})
        return (_reflow_collapsed(final),
                {"violation": "newline_collapse",
                 "checks": checks})
    if streamed.strip() and not checks["stream_eq_final"]:
        draft = trim_raw_dump(streamed)[0].rstrip()
        if len(draft.strip()) >= 80:
            return (_with_guard_line(draft),
                    {"violation": "final_replace", "checks": checks})
    if _is_dump(final):
        clean = trim_raw_dump(final)[0]
        return clean, {"violation": "raw_artifact", "checks": checks}
    return final, {"violation": None, "checks": checks}
