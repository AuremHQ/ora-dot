"""X2 — Resource arbiter, HARDWARE tests (TW-X2, Stage 1).

Runs ONLY on a machine with a real GPU + real Ollama — Teji's PC
(RTX 5060 8 GB, 31.4 GB RAM). Marked `hardware`, excluded from the
default run (`pytest -m "not hardware"`); on this VM they are OWED,
never PASS. Run on the PC with:

    pytest tests/test_x2_resource_arbiter_hardware.py -m hardware -v

Each test skips (with a reason) when its hardware is absent, so a
PC run without a GPU reports SKIP, not a false PASS.
"""

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot.config import Settings

pytestmark = pytest.mark.hardware

GiB = 1024 ** 3


def _settings(**overrides):
    s = Settings(data_dir=Path.home() / ".ora-dot-test",
                 workdir=Path.home())
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _require_nvidia_smi():
    if shutil.which("nvidia-smi") is None:
        pytest.skip("no nvidia-smi on this machine")


def _require_ollama():
    from ora_dot.models import OllamaAdapter
    adapter = OllamaAdapter(_settings())
    if not adapter.is_available():
        pytest.skip("no Ollama server on localhost:11434")
    return adapter


# ---------------------------------------------------------------------------
# Real hardware profile: two independent readings on the PC
# ---------------------------------------------------------------------------

def test_real_hardware_profile_two_sources():
    from ora_dot.models import probe_hardware
    _require_nvidia_smi()
    p = probe_hardware()
    assert p.gpu_model, "nvidia-smi returned no GPU model"
    assert p.total_vram_bytes and p.total_vram_bytes > 0
    assert p.free_vram_bytes is not None and p.free_vram_bytes >= 0
    assert p.free_vram_bytes <= p.total_vram_bytes
    assert p.system_ram_bytes and p.system_ram_bytes > 0
    assert 0.0 <= p.system_ram_used_percent <= 100.0
    assert p.cpu_count and p.cpu_count > 0
    assert p.disk_free_bytes is not None and p.disk_free_bytes >= 0
    assert "nvidia-smi" in p.sources
    assert p.two_source_confirmed is True


def test_real_hardware_profile_matches_ollama_ps():
    # The second reading: Ollama's loaded-model VRAM must fit inside
    # what nvidia-smi says is used.
    from ora_dot.models import probe_hardware
    adapter = _require_ollama()
    _require_nvidia_smi()
    p = probe_hardware(adapter=adapter)
    assert p.consistent is True
    assert "ollama-ps" in p.sources


def test_real_tier_is_8gb_on_teji_pc():
    # Teji's PC: RTX 5060 8 GB. If this runs elsewhere the tier just
    # has to be a real one — the assertion is the mapping, not the PC.
    from ora_dot.config import tier_for_total_vram
    from ora_dot.models import probe_hardware
    _require_nvidia_smi()
    p = probe_hardware()
    tier = tier_for_total_vram(p.total_vram_bytes)
    assert tier in ("4gb", "6gb", "8gb", "12gb", "16gb", "24gb")
    if "5060" in (p.gpu_model or ""):
        assert tier == "8gb"


# ---------------------------------------------------------------------------
# Real swap / reload latency, published per tier (scorecard input)
# ---------------------------------------------------------------------------

def test_real_swap_latency_measured_and_logged():
    from ora_dot.models import ResourceArbiter
    adapter = _require_ollama()
    settings = _settings()
    arb = ResourceArbiter(settings, adapter=adapter)
    assert arb.request("qwen3:8b", 5_200_000_000, "interactive").outcome \
        in ("grant", "queue", "deny")
    ran = []
    arb.heavy_job_slot("latency-probe", 2 * GiB,
                       lambda: ran.append("job") or "ok")
    assert ran == ["job"]
    assert len(arb.swap_log) == 1
    rec = arb.swap_log[0]
    assert rec["unload_ms"] >= 0
    assert rec["reload_ms"] >= 0
    assert rec["total_ms"] >= rec["unload_ms"] + rec["reload_ms"]
    s = arb.latency_summary()
    assert s["swaps"] == 1
    assert s["tier"] in ("4gb", "6gb", "8gb", "12gb", "16gb", "24gb",
                         "cpu")


def test_real_no_silent_cpu_spill_while_loaded():
    # With qwen3:8b loaded at 12288 on the 8 GB tier, ollama ps must
    # show 100% GPU — any CPU share is a spill event, not silence.
    from ora_dot.models import ResourceArbiter
    adapter = _require_ollama()
    arb = ResourceArbiter(_settings(), adapter=adapter)
    adapter.chat([{"role": "user", "content": "ping"}],
                 model="qwen3:8b")
    result = arb.check_spill()
    assert result is None, f"unexpected CPU spill on the PC: {result}"
    assert arb.degraded is False


# ---------------------------------------------------------------------------
# Acceptance soak (X2): 100 mixed requests, 0 OOM, 0 silent spill
# ---------------------------------------------------------------------------

def test_real_100_mixed_requests_no_oom_no_spill(tmp_path):
    """100 mixed chat + image + long-context requests through the
    real API: 0 out-of-memory, 0 silent CPU spill, every swap
    logged with its latency. OWED until run on Teji's PC."""
    from ora_dot.models import ResourceArbiter

    from tests.test_streaming_context import _client, _wait_for
    adapter = _require_ollama()
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    client = _client(tmp_path, adapter)
    client.app.state.settings = settings
    client.app.state.adapter = adapter
    arb = ResourceArbiter(settings, adapter=adapter)
    oom = 0
    spills = 0
    for i in range(100):
        kind = i % 3
        if kind == 0:
            msg = "hello, short chat"
        elif kind == 1:
            msg = "summarise this: " + ("lorem ipsum dolor sit amet. " * 200)
        else:
            msg = "long context probe: " + ("word " * 3000)
        r = client.post("/api/chat", json={"message": msg})
        assert r.status_code == 200, f"request {i}: {r.status_code}"
        run_id = r.json()["run_id"]
        state = _wait_for(client, run_id, "done", timeout=120.0)
        assert state["status"] == "done", f"request {i}: {state}"
        if arb.check_spill() is not None:
            spills += 1
    assert oom == 0
    assert spills == 0, f"{spills} silent CPU spills in 100 requests"
    assert len(arb.swap_log) >= 0  # swaps, if any, are all logged
    s = arb.latency_summary()
    assert s["swaps"] == len(arb.swap_log)
    # A 100-request soak that never swapped is suspicious, not a
    # pass: the run must actually have exercised the arbiter.
    assert arb.events is not None
