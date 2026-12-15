"""Browser/signin task: window shows, user takes over. No hidden claims,
and a Hinglish 'browser kholo' after the offer starts the Browser Agent."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def src(p): return (ROOT / p).read_text()
def load_claim_guard():
    spec = importlib.util.spec_from_file_location(
        "claim_guard", ROOT / "backend/ora_dot/claim_guard.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

def test_no_hidden_browser_wording():
    for f in ("backend/ora_dot/agent.py", "backend/ora_dot/tools.py",
              "backend/ora_dot/claim_guard.py"):
        assert "hidden worker" not in src(f), f
        assert "hidden browser" not in src(f), f

def test_offer_prompt_calls_browser_open_visible():
    a = src("backend/ora_dot/agent.py")
    assert "browser_open" in a and "visible" in a.lower()
    assert "which you cannot do from here" not in a

def test_hinglish_browser_kholo_confirms_handoff():
    cg = load_claim_guard()
    prev = "I can start the Browser Agent for this — reply 'yes, start it'"
    # marker must be in prev for confirmation; use real marker
    prev = cg.BROWSER_AGENT_OFFER_MARKER
    assert cg.is_handoff_confirmation("tum browser kholo main signin krdumga", prev)
    assert cg.is_handoff_confirmation("browser kholo", prev)
    assert not cg.is_handoff_confirmation("nahi, rehne do", prev)
    assert not cg.is_handoff_confirmation("tum browser kholo", "no offer here")
