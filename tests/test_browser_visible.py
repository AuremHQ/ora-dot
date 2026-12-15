"""Browser window must show by default so the user can take over
(login/2FA), and open must not hang past the parent timeout."""
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def src(p): return (ROOT/p).read_text()
def test_headed_by_default():
    assert "browser_headed: bool = True" in src("backend/ora_dot/config.py")
def test_open_ensures_visible_window():
    b=src("backend/ora_dot/browser.py")
    assert "def open(self, url" in b and "start(headed=True)" in b
def test_goto_does_not_hang_on_domcontentloaded():
    w=src("backend/ora_dot/browser_worker.py")
    assert 'wait_until="commit"' in w
    assert 'page.inner_text("body", timeout=5000)' in w
    assert "bring_to_front" in w
def test_parent_timeout_covers_slow_github():
    assert "browser_timeout_seconds: int = 120" in src("backend/ora_dot/config.py")
