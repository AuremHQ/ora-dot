"""Tests for the browser-use driver: Dot-authored cell templates,
telemetry off before import, the URL allow-list, and the secret
placeholder. No live browser is launched here — the driver is never
started. A live proof against the demo portal is owed on Teji's PC
(real Chrome); see docs/dot-browser-agent-design.md."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser_use_driver as driver_mod  # noqa: E402
from ora_dot.browser_use_driver import (  # noqa: E402
    BrowserUseDriver,
    BrowserUseError,
    cell_click_at,
    cell_download_check,
    cell_focus,
    cell_locate,
    cell_navigate,
    cell_open,
    cell_read,
    cell_type_secret,
    cell_type_text,
    is_secret_placeholder,
)
from ora_dot.config import Settings  # noqa: E402

DEMO_URL = "http://127.0.0.1:8898/demo/invoices"


def _driver(tmp_path, **kw):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                        browser_driver="browser-use")
    return BrowserUseDriver(settings, **kw)


# --- Cell templates: Dot authors every cell; the model never does --------

def test_cell_open_navigates_and_reads_page():
    code = cell_open("https://example.com/invoices")
    assert "Page.navigate" in code
    assert '"https://example.com/invoices"' in code
    assert "document.body" in code
    # No raw CDP handle, no eval of model text — the URL is JSON-encoded.
    assert "eval(" not in code


def test_cell_read_returns_title_url_text():
    code = cell_read()
    assert "document.title" in code
    assert "location.href" in code


def test_cell_locate_reports_shape_not_value():
    code = cell_locate("#password")
    assert "querySelector" in code
    assert "getBoundingClientRect" in code
    assert "type" in code and "autocomplete" in code


def test_cell_click_uses_coordinates_only():
    code = cell_click_at(120.5, 44.0)
    assert "dispatchMouseEvent" in code
    assert "120.5" in code and "44.0" in code


def test_cell_focus_and_type_text():
    assert "el.focus()" in cell_focus("#email")
    assert "Input.insertText" in cell_type_text("hello")


def test_cell_type_secret_names_the_secret_not_the_value():
    code = cell_type_secret("password")
    assert "type_secret" in code
    assert '"password"' in code
    assert "s3cret" not in code


def test_cell_navigate_does_not_read_page_text():
    code = cell_navigate("https://example.com/file.pdf")
    assert "Page.navigate" in code
    assert "document.body" not in code


def test_cell_download_check_reads_content_type_only():
    code = cell_download_check()
    assert "contentType" in code
    assert "document.body" not in code


# --- Telemetry off before import -------------------------------------------

def test_telemetry_off_at_import():
    # Set at module import, before browser_use is ever imported.
    assert os.environ.get("ANONYMIZED_TELEMETRY") == "false"
    assert os.environ.get("BROWSER_USE_NO_UPDATE_CHECK") == "1"


# --- Secret placeholder -----------------------------------------------------

def test_is_secret_placeholder():
    assert is_secret_placeholder("<secret:password>") == "password"
    assert is_secret_placeholder("<secret:api-key_1>") == "api-key_1"
    assert is_secret_placeholder("plain-password") is None
    assert is_secret_placeholder("<secret:>") is None
    assert is_secret_placeholder("") is None
    assert is_secret_placeholder("<secret:password> ") == "password"


# --- URL allow-list (no live browser, no DNS) -------------------------------

def test_demo_loopback_allowed(tmp_path):
    d = _driver(tmp_path)
    d._check_url(DEMO_URL)  # must not raise


def test_other_loopback_refused(tmp_path):
    d = _driver(tmp_path)
    for url in ("http://127.0.0.1:8898/other",
                "http://localhost:3000/admin",
                "http://127.0.0.1:8898/demo/other"):
        try:
            d._check_url(url)
        except BrowserUseError as e:
            assert "demo" in str(e).lower()
        else:
            raise AssertionError(f"{url} was allowed")


def test_non_http_scheme_refused(tmp_path):
    d = _driver(tmp_path)
    try:
        d._check_url("file:///etc/passwd")
    except BrowserUseError as e:
        assert "http" in str(e).lower()
    else:
        raise AssertionError("file:// was allowed")


def test_driver_defaults(tmp_path):
    d = _driver(tmp_path)
    assert d.kind == "chromium"
    assert d.headless is True
    assert d.running is False
    assert d.secrets == {}
    assert d.allowed_domains == []


# --- No-deadlock regression (live proof, Nov 24) ---------------------------
# The public methods take the lock and then call start(), which takes
# it again. With a plain Lock that deadlocked on the very first call:
# open_page never returned, no Chrome ever launched. The lock must be
# reentrant. This test stubs the browser start (no live browser) and
# proves open() returns instead of hanging.

def test_open_calls_start_without_deadlock(tmp_path, monkeypatch):
    import threading

    d = _driver(tmp_path)

    async def fake_start():
        d._browser = object()
        d._repl = object()
        d._started = True

    def fake_exec(code):
        assert "Page.navigate" in code
        return {"url": DEMO_URL, "title": "Sign in",
                "text": "Sign in to your billing account"}

    monkeypatch.setattr(d, "_start_async", fake_start)
    monkeypatch.setattr(d, "_exec", fake_exec)
    result: dict = {}
    done = threading.Event()

    def run_open():
        result.update(d.open(DEMO_URL))
        done.set()

    t = threading.Thread(target=run_open, daemon=True)
    t.start()
    assert done.wait(timeout=10), \
        "open() hung — the driver lock is not reentrant"
    assert result.get("ok") is True
    assert result.get("title") == "Sign in"


def test_no_cell_uses_bu():
    """`bu` exists ONLY in ultrafast mode (BU_MODE=ultrafast). In the
    default mode the REPL has no `bu` — bu.settle() raised NameError
    and killed every navigation cell before it read the page (found
    live, Nov 24). Cells may only use names the default REPL provides:
    cdp, type_secret, and plain stdlib."""
    import ora_dot.browser_use_driver as mod

    calls = {
        "cell_open": ("https://example.com/",),
        "cell_read": (),
        "cell_locate": ("#x",),
        "cell_click_at": (1.0, 2.0),
        "cell_focus": ("#x",),
        "cell_type_text": ("text",),
        "cell_type_secret": ("password",),
        "cell_navigate": ("https://example.com/",),
        "cell_download_check": (),
    }
    for name, args in calls.items():
        code = getattr(mod, name)(*args)
        assert "bu." not in code, name
        assert "bu.settle" not in code, name


def test_cells_are_valid_python():
    """Every generated cell must parse — a syntax error in a template
    would only surface live, mid-run, as a cell error."""
    import ast

    import ora_dot.browser_use_driver as mod

    calls = {
        "cell_open": ("https://example.com/",),
        "cell_read": (),
        "cell_locate": ("#x",),
        "cell_click_at": (1.0, 2.0),
        "cell_focus": ("#x",),
        "cell_type_text": ("text",),
        "cell_type_secret": ("password",),
        "cell_navigate": ("https://example.com/",),
        "cell_download_check": (),
    }
    for name, args in calls.items():
        code = getattr(mod, name)(*args)
        ast.parse(code)
        # Reads go through the defensive _v() accessor, never direct
        # ['result']['result'] indexing (a mid-navigation evaluate
        # comes back without a 'result' key — found live, Nov 24).
        if "Runtime.evaluate" in code:
            assert "_v(" in code, name
            assert "['result']['result']" not in code, name


def test_click_waits_for_navigation_to_start():
    """A form-submit click starts navigating a beat after the mouse
    events. Without a pause first, readyState is still 'complete' on
    the old page and the cell reports the old URL (found live, Nov 24).
    """
    code = cell_click_at(10.0, 20.0)
    sleep_at = code.index("time.sleep(0.5)")
    ready_at = code.index("document.readyState")
    assert sleep_at < ready_at
