import pathlib
import re

W = pathlib.Path(__file__).resolve().parents[1]
def test_dot_turn_gap_marks():
    fails = []
    css = (W/"frontend/src/styles.css").read_text()

    # 1 Turn gap: user task and system reply were too close (.col gap 16px)
    m = re.search(r"\.col \{([^}]*)\}", css)
    gap = None
    if m:
        g = re.search(r"gap:\s*(\d+)px", m.group(1))
        gap = int(g.group(1)) if g else None
    if gap is None or gap < 26:
        fails.append(f"turn gap too small: {gap}px (want >=26)")

    # 2 Human mark before user task, robot mark before reply (paper, light)
    for sel, emoji in [(r"\.msg-user::before", "🧑"), (r"\.answer::before", "🤖")]:
        m = re.search(sel + r" \{([^}]*)\}", css)
        if not m:
            fails.append(f"{sel} mark missing")
        elif emoji not in m.group(1):
            fails.append(f"{sel} missing {emoji}")
        elif "#" in m.group(1):
            fails.append(f"new hex colour in {sel} (colours untouched)")

    # 3 Marks need room: both sides indent text past the mark, no bubble
    for sel in [r"\.msg-user", r"\.answer"]:
        m = re.search(sel + r" \{([^}]*)\}", css)
        if not m or "position: relative" not in m.group(1):
            fails.append(f"{sel} not position:relative for mark")
        elif "background: transparent" not in m.group(1):
            fails.append(f"{sel} lost paper transparency (bubble?)")
    assert not fails, fails
