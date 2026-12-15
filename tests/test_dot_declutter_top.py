import pathlib
import re

W = pathlib.Path(__file__).resolve().parents[1]
def test_dot_declutter_top():
    fails = []
    css = (W/"frontend/src/styles.css").read_text()
    app = (W/"frontend/src/App.tsx").read_text()
    voice = (W/"frontend/src/components/ComposerVoice.tsx").read_text()

    # 1 No vertical line beside the user's task (Teji screenshot X)
    m = re.search(r"\.msg-user \{([^}]*)\}", css)
    if not m:
        fails.append(".msg-user rule missing")
    elif re.search(r"border-left:\s*[1-9]", m.group(1)):
        fails.append("vertical line still on .msg-user")

    # 2 No language chip in composer; language lives in Settings/Voice
    if "stt-chip" in voice or "Speech language" in voice:
        fails.append("language select still in composer")
    if "mic-btn" not in voice:
        fails.append("mic button gone (must stay)")

    # 3 Project controls merged into the New chat row (left top),
    #    not a separate centred bar above the thread
    row = re.search(r'className="actions"[^>]*>(.*?)</div>', app, re.DOTALL)
    if not row or "New chat" not in row.group(1) or "ProjectsBar" not in row.group(1):
        fails.append("ProjectsBar not merged into New chat row")
    bar = re.search(r"\.projects-bar \{([^}]*)\}", css)
    if bar and "margin: 0 auto" in bar.group(1):
        fails.append("projects-bar still centred as its own bar")

    # 4 Skill select hidden while Auto; shown when a skill is picked
    if "skillId" not in app or "Auto — Dot picks the skill" not in app:
        fails.append("skill select/auto option gone entirely")
    if not re.search(r"skillId\s*!==\s*\"\"|skillOpen", app):
        fails.append("skill select not conditionally hidden on Auto")

    # Colours untouched in touched rules: no new hex in msg-user/projects-bar
    for sel in [r"\.msg-user", r"\.projects-bar"]:
        m = re.search(sel + r" \{([^}]*)\}", css)
        if m and "#" in m.group(1):
            fails.append(f"new hex colour in {sel}")
    assert not fails, fails
