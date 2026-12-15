import pathlib
import re

W = pathlib.Path(__file__).resolve().parents[1]
def test_dot_plus_menu():
    fails = []
    app = (W/"frontend/src/App.tsx").read_text()
    css = (W/"frontend/src/styles.css").read_text()
    # 1 copy button becomes done tick after click (both user + assistant)
    if app.count('className="copy-done-tick"') < 2:
        fails.append("copy done-tick svg missing on user/assistant copy buttons")
    if "M20 6 9 17l-5-5" not in app:
        fails.append("tick path missing")
    # 2 bottom box merged into + menu: no composer-tools / hint / clear row outside menu
    if 'className="composer-tools"' in app:
        fails.append("bottom composer-tools row still rendered")
    if 'className="hint">\n                  Drop or paste' in app:
        fails.append("bottom drop/paste hint still rendered")
    if 'className="plus-menu"' not in app:
        fails.append("plus menu missing")
    for label in ["Attach a file or image", "Past chats", "Temporary", "Copy last answer", "Clear"]:
        if label not in app:
            fails.append(f"plus menu item missing: {label}")
    if "<PromptLibrary" not in app or "<ChatExportMenu" not in app:
        fails.append("Prompts/Export not merged into plus menu")
    # 3 + toggle wide with real CSS
    m = re.search(r"\.plus \{([^}]*)\}", css)
    if not m:
        fails.append(".plus CSS missing (button unstyled/pichku)")
    else:
        body = m.group(1)
        w = re.search(r"width:\s*(\d+)px", body)
        if not w or int(w.group(1)) < 44:
            fails.append(f".plus width too small: {body.strip()[:80]}")
    assert not fails, fails
