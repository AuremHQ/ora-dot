import pathlib
import re

W = pathlib.Path(__file__).resolve().parents[1]
def test_dot_paper_composer_popup():
    fails = []
    # 1 CMD popup: every subprocess.run/Popen in browser_worker has CREATE_NO_WINDOW nearby
    bw = (W/"backend/ora_dot/browser_worker.py").read_text()
    for m in re.finditer(r"subprocess\.(run|Popen)\(", bw):
        window = bw[m.start():m.start()+600]
        if "CREATE_NO_WINDOW" not in window.split("\n    )\n")[0]:
            fails.append(f"browser_worker subprocess at {bw[:m.start()].count(chr(10))+1} missing CREATE_NO_WINDOW")
    # 2 alignment
    css = (W/"frontend/src/styles.css").read_text()
    mu = re.search(r"\.msg-user \{([^}]*)\}", css).group(1)
    if "text-align: left" not in mu: fails.append(".msg-user text not left-aligned")
    if "align-self: stretch" not in mu: fails.append(".msg-user not full paper width")
    if "background: transparent" not in mu: fails.append(".msg-user bubble background")
    # Teji 2026-12-14 (later): vertical line beside task removed
    if re.search(r"border-left:\s*[1-9]", mu): fails.append(".msg-user vertical line back")
    # 3 composer expand
    app = (W/"frontend/src/App.tsx").read_text()
    if "autoResizeComposer" not in app: fails.append("composer auto-resize missing")
    ta = re.search(r"\.input-row textarea \{([^}]*)\}", css).group(1)
    if "overflow-y: auto" not in ta: fails.append("composer overflow-y auto missing")
    if "max-height" not in ta: fails.append("composer max-height missing")
    assert not fails, fails
