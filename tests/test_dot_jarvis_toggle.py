import pathlib
import re

W = pathlib.Path(__file__).resolve().parents[1]
def test_dot_jarvis_toggle():
    fails = []
    app = (W/"frontend/src/App.tsx").read_text()
    cv = (W/"frontend/src/components/ComposerVoice.tsx").read_text()
    css = (W/"frontend/src/styles.css").read_text()

    # 1 Jarvis toggle slot lives in the top header, NOT in the
    #   composer row (Teji, 2026-12-15, merged in #169). Spec change:
    #   this used to pin "inside input-row before Send".
    i_row = app.find('className="input-row"')
    i_slot = app.find('className="jarvis-slot"')
    i_send = app.find('className="send"', i_row)
    if not (0 <= i_slot < i_row < i_send):
        fails.append("jarvis-slot not in the top header (before input-row)")
    if "jarvisSlot={jarvisSlot}" not in app:
        fails.append("App does not pass jarvisSlot to ComposerVoice")

    # 2 Toggle identity is unmistakable: visible Jarvis label + P2P aria/title
    if 'aria-label="Jarvis P2P realtime talk"' not in cv:
        fails.append("Jarvis P2P aria-label missing")
    if ">Jarvis<" not in cv and "Jarvis\n" not in cv:
        fails.append("visible Jarvis label missing")
    if "jarvis-toggle" not in cv:
        fails.append("jarvis-toggle class missing")

    # 3 Engine missing: button must NOT be disabled for that reason, click
    #    shows a clear message, and never fakes live
    if "engine_available || props.disabled" in cv:
        fails.append("toggle still disabled when engine missing (click does nothing)")
    if "installed nahi hai" not in cv:
        fails.append("clear engine-not-installed message missing")
    if "setJarvisNote" not in cv:
        fails.append("jarvis note state missing")

    # 4 Toggle behaviour: active -> end, inactive+engine -> start
    seg = cv[cv.find("const toggleJarvis"):cv.find("const jarvisToggle")]
    if "if (liveActive)" not in seg or "live.end()" not in seg:
        fails.append("toggle does not end live session when active")

    # 5 CSS exists, existing colour vars only (no new hex in jarvis rules)
    m = re.search(r"\.jarvis-toggle \{([^}]*)\}", css)
    if not m:
        fails.append(".jarvis-toggle CSS missing")
    elif "#" in m.group(1):
        fails.append("new hex colour in .jarvis-toggle (colours must stay untouched)")

    # 6 Mic (dictation) merged with Send at the END of the composer row
    #   (#169, spec change): + first, then textarea, then Send, with the
    #   mic-slot sharing Send's footprint; Jarvis is in the header.
    i_plus = app.find('className="plus-wrap"', i_row)
    i_mic = app.find('className="mic-slot"', i_row)
    i_ta = app.find("<textarea", i_row)
    if not (0 <= i_slot < i_row < i_plus < i_ta < i_send < i_mic):
        fails.append("composer order wrong: + / textarea / Send+mic, Jarvis in header")
    if "micSlot={micSlot}" not in app:
        fails.append("App does not pass micSlot to ComposerVoice")
    if "createPortal(micControls, props.micSlot)" not in cv:
        fails.append("mic controls not portalled into mic slot")
    if 'aria-label={dictating ? "Stop dictation" : "Dictate"}' not in cv:
        fails.append("dictation mic button missing")
    assert not fails, fails
