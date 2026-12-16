from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT/"frontend/src/App.tsx").read_text()
CSS = (ROOT/"frontend/src/styles.css").read_text()

def test_no_dashed_vertical_line_on_uncited_answer():
    assert "border-left: 2px dashed" not in CSS
    block = CSS.split(".answer.uncited {")[1].split("}")[0]
    assert "dashed" not in block

def test_sidebar_fully_hides_when_typing_starts():
    assert "sidebarHidden" in APP
    assert "nav-hidden" in APP and ".app.nav-hidden" in CSS
    # typing in composer hides it
    assert "setSidebarHidden(true)" in APP

def test_sidebar_returns_only_via_top_toggle():
    assert "handleSidebarToggle" in APP
    # no auto-show on blur/focus-out
    assert "onBlur" not in APP.split("Ask Dot")[0].split("<textarea")[-1]
