"""Final collapse phir (2026-12-17, post-commit processing).

Asal shape: stream 65 lines, final 1 line, tail par approval
line. Source commit_reply ke BAAD chalne wala capability guard
tha: _sentences() ka split newline bhi kha gaya
(_SENTENCE_SPLIT me \\n+) aur har strip_* kept sentences ko
" ".join kar deta tha — permission sawaal kata to approval tail
usi ek line ke end par chipak gaya. Copy box bhi toot gaya.
Rule: post-commit guard line/fence structure kabhi na tode;
fenced copy content verbatim; approval tail apni line par.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import capability_routing
from ora_dot.reply_quality import apply_reply_quality, commit_reply


def _stream_65():
    lines = ["Ye raha Scanner prompt, copy karke paste kar do:",
             "```markdown"]
    for i in range(1, 61):
        lines.append(
            f"Rule {i}: har file dhyaan se padho, evidence do.")
    lines += ["```",
              "Prompt pura hai, kuch kata nahi.",
              "Kya ijazat hai?"]
    assert len(lines) == 65
    return "\n".join(lines)


def _post_commit(message, stream, final, pending=None):
    """agent.py wala asal order: commit -> quality -> capability."""
    reply, _lock = commit_reply(stream, final)
    reply, _quality = apply_reply_quality(reply)
    reply, info = capability_routing.apply_capability_guard(
        message, reply, checked="checked: shell ✓",
        routes={"shell": True, "github": True, "github_mcp": False,
                "browser": False, "vision": True},
        pending_approvals=pending)
    return reply, info


def test_post_commit_guard_never_collapses_65_line_copy_box():
    stream = _stream_65()
    final, info = _post_commit(
        "Scanner prompt refined version chat me do", stream, stream,
        pending=[{"id": 1}])
    lines = final.splitlines()
    # 1-line collapse kabhi nahi; copy box apni lines par.
    assert len(lines) >= 65
    assert lines[1] == "```markdown"
    assert lines[61] == "Rule 60: har file dhyaan se padho, evidence do."
    assert lines[62] == "```"
    assert "Prompt pura hai, kuch kata nahi." in lines
    # Prose ijazat kata, approval tail apni alag line par.
    assert "Kya ijazat hai?" not in final
    assert info["prose_permission_stripped"] is True
    assert lines[-1].startswith("Approval card khul gaya hai")


def test_capability_guard_noop_preserves_reply_exactly():
    stream = _stream_65().replace("\nKya ijazat hai?", "")
    final, info = _post_commit(
        "Scanner prompt refined version chat me do", stream, stream)
    assert final == stream
    assert info["prose_permission_stripped"] is False
    assert info["update_question_stripped"] is False


def test_false_missing_claim_rewrite_keeps_copy_box_lines():
    reply = "\n".join(
        ["Mere paas tools nahi hain.", "```markdown"]
        + [f"Rule {i}: evidence ke bina report nahi." for i in range(1, 21)]
        + ["```", "Ye prompt pura hai."])
    final, info = capability_routing.apply_capability_guard(
        "repo scan karo", reply, checked="checked: shell ✓",
        routes={"shell": True, "github": True, "github_mcp": False,
                "browser": False, "vision": True})
    lines = final.splitlines()
    assert info["false_claim"] is True
    assert len(lines) >= 24
    assert "```markdown" in lines and "```" in lines
    assert "Rule 20: evidence ke bina report nahi." in lines
    assert "Ye prompt pura hai." in lines
    assert any(line.startswith("Repo scan ka rasta hai")
               for line in lines)
