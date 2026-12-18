"""Copy-box broken (Teji screenshot 2026-12-17 19:14).

Scanner v2 prompt fenced copy box me tha: guard ke caps (reply
40 lines, listing 15, long line 500) fence ke ANDAR bhi kaat
rahe the — prompt kata, fence band nahi hua, baaki prose box ke
bahar leak, end me 'reply lamba tha, kaat diya'. Rule: fenced
copy content kabhi kata nahi; caps sirf fence ke bahar; unclosed
fence band karo taaki renderer poora box banaye.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.house_rules import HOUSE_RULES  # noqa: E402
from ora_dot.reply_quality import apply_reply_quality  # noqa: E402


def _scanner_reply(lines=80):
    body = "\n".join(
        f"{i}. Rule {i}: file{i}.py check karo, evidence do."
        for i in range(1, lines + 1))
    long_line = "Lambi line: " + "shabd " * 150
    return ("Ye raha Scanner v2, copy kar lo:\n\n```markdown\n"
            "# SCANNER\n" + body + "\n" + long_line +
            "\nAKHRI LINE — ye kabhi na kate.\n```\nBas, paste kar do.")


def test_fenced_prompt_never_cut_by_caps():
    reply = _scanner_reply()
    clean, _info = apply_reply_quality(reply)
    assert "AKHRI LINE" in clean
    assert "Rule 80" in clean
    assert "kaat diya" not in clean
    assert clean.count("```") == 2


def test_unclosed_fence_closed_content_intact():
    reply = _scanner_reply().replace("\n```\nBas, paste kar do.", "")
    clean, _info = apply_reply_quality(reply)
    assert "AKHRI LINE" in clean
    assert clean.rstrip().endswith("```")


def test_dump_outside_fence_still_trimmed():
    names = " ".join(f"f{i}.ps1" for i in range(80))
    reply = (f"C:\\Users\\tejis (80 items): {names}\n\n"
             "```\ncopy wala prompt pura rahega\n```")
    clean, info = apply_reply_quality(reply)
    assert "f79.ps1" not in clean
    assert "copy wala prompt pura rahega" in clean
    assert info and info.get("dump_trimmed")


def test_house_rule_copy_content_never_cut():
    assert "copy" in HOUSE_RULES.lower()
    assert "kabhi kata nahi" in HOUSE_RULES


def _inline_chunk_reply():
    body = "\n".join(
        f"{i}. Rule {i}: evidence do, guess banned hai."
        for i in range(1, 31))
    return ("Neeche chunk 1/3 hai: **CHUNK 1/3 (part 1)** "
            "```markdown # SCANNER — SYSTEM INSTRUCTIONS (v2)\n"
            + body +
            "\nAKHRI LINE chunk ki. ``` **Chunk 2/3 ke liye "
            "\"next\" bolo.**")


def test_inline_fence_becomes_own_line_copy_box():
    # Teji video 2026-12-17 19:20: fence line ke beech me tha,
    # box bana hi nahi, poora prompt plain/inline-code wall.
    clean, _info = apply_reply_quality(_inline_chunk_reply())
    lines = clean.split("\n")
    assert "```markdown" in lines
    assert "```" in lines
    assert "# SCANNER — SYSTEM INSTRUCTIONS (v2)" in lines
    assert "AKHRI LINE chunk ki." in lines
    assert any("Chunk 2/3" in ln and "```" not in ln
               for ln in lines)
    assert "Rule 30" in clean
    assert "kaat diya" not in clean


def test_short_inline_fence_mention_untouched():
    reply = "Fence aise likho ``` code ``` bas, samajh gaye?"
    clean, _info = apply_reply_quality(reply)
    assert clean == reply
