"""X2 — Resource arbiter (TW-X2, Stage 1).

TESTS ONLY. No implementation lives here; every test below MUST fail
(red) until the implementer builds the X2 surface in
``backend/ora_dot/config.py`` and ``backend/ora_dot/models.py``.

Contract surface the implementer must provide (contract.md §7, L3):

config.py
  Settings fields (env-parsed in Settings.from_env):
    ollama_flash_attention: bool   (OLLAMA_FLASH_ATTENTION, default True)
    ollama_kv_cache_type: str      (OLLAMA_KV_CACHE_TYPE, default "f16";
                                    allowed {"f16", "q8_0", "q4_0"})
    ollama_max_loaded_models: int  (OLLAMA_MAX_LOADED_MODELS, default 1)
    ollama_num_parallel: int       (OLLAMA_NUM_PARALLEL, default 1)
    ollama_keep_alive: str         (OLLAMA_KEEP_ALIVE, default "5m";
                                    "0" unloads at once)
    Settings.ollama_server_env() -> dict[str, str] with the five
    OLLAMA_* vars above, values as strings ("1"/"0" for the bool).
  tier_for_total_vram(total_vram_bytes) -> "cpu"|"4gb"|"6gb"|"8gb"|
      "12gb"|"16gb"|"24gb"  (None/0/negative -> "cpu")
  kv_cache_bytes(num_ctx, kv_cache_type, *, layers=36, kv_heads=8,
      head_dim=128) -> int
      KV bytes = 2 * layers * kv_heads * head_dim * bytes_per_elem
      * num_ctx, with f16=2 B, q8_0=1 B, q4_0=0.5 B per element.
      (36/8/128 are qwen3:8b's published dims; L6 keeps qwen3:8b.)
  tier_budget(tier, *, num_ctx=12288, kv_cache_type="f16",
      weights_bytes=5_200_000_000, media_bytes=2_147_483_648,
      total_bytes=None) -> dict with keys: tier, total_bytes,
      weights_bytes, kv_bytes, media_bytes, safety_margin_bytes,
      used_bytes, free_bytes, fits_llm, fits_llm_plus_media.
      Safety margin = max(512 MiB, 5% of total). Tier totals are
      4/6/8/12/16/24 GiB; "cpu" needs total_bytes (system RAM).
  ollama_settings_for_tier(tier) -> dict with keys
      flash_attention, kv_cache_type, max_loaded_models,
      num_parallel, keep_alive. max_loaded_models is 1 on tiers
      <= 8 GB; num_parallel is 1 unless measured.

models.py
  parse_nvidia_smi_csv(text) -> dict | None
      Parses `nvidia-smi --query-gpu=name,driver_version,memory.total,
      memory.free --format=csv,noheader,nounits` output, e.g.
      "NVIDIA GeForce RTX 5060, 580.00, 8188, 7000" ->
      {"gpu_model","driver_version","total_vram_bytes",
       "free_vram_bytes"}. None on empty/garbage input.
  parse_ollama_ps(models) -> dict with keys total_size_bytes,
      total_vram_bytes, cpu_bytes, cpu_share (0.0..1.0), entries.
      cpu_bytes = sum(max(0, size - size_vram)).
  HardwareProfile dataclass + collect_hardware_profile(*,
      nvidia_smi_text=None, ollama_ps_models=None, meminfo_text=None,
      cpuinfo_text=None, disk_free_bytes=None,
      system_ram_bytes=None) -> HardwareProfile with fields
      gpu_model, driver_version, total_vram_bytes, free_vram_bytes,
      system_ram_bytes, system_ram_used_percent, cpu_model,
      cpu_count, disk_free_bytes, sources (list[str]),
      two_source_confirmed (bool), consistent (bool).
      Two independent readings: nvidia-smi AND (ollama ps or an OS
      counter). consistent is False when Ollama reports more VRAM
      loaded than nvidia-smi says is used (beyond 256 MiB tolerance).
  probe_hardware(adapter=None) -> HardwareProfile — the REAL probe:
      runs `nvidia-smi` via subprocess with an argv LIST (never
      shell=True) and reads /proc/meminfo, /proc/cpuinfo, disk free.
      Hardware-marked tests only (see test_x2_resource_arbiter_
      hardware.py); the deterministic tests below use the pure
      collect_hardware_profile / parse_* functions.
  estimate_prompt_bytes(prompt, *, kv_cache_type="f16") -> int
      KV bytes the prompt's tokens need (len(prompt)//4 tokens,
      4 chars/token estimate). None -> ValueError.
  AdmissionDecision dataclass: outcome in {"grant","queue","deny"},
      reason: str, model, estimated_bytes, priority,
      resident_bytes, free_bytes.
  ResourceArbiter(settings, *, adapter=None, llm_controller=None,
      event_sink=None, tier=None, total_vram_bytes=None, clock=None)
      - budget_bytes: tier total minus safety margin.
      - request(model, estimated_bytes, priority) -> decision.
        Priorities: "interactive" > "approval" > "background".
        grant when it fits in free budget; queue when it could fit
        after lower-priority residents leave; deny when it can never
        fit (estimated > budget). Validation errors are ValueError.
      - release(model): free a resident; promote queued entries
        that now fit, highest priority first.
      - queued: list of queued decisions, priority-ordered.
      - heavy_job_slot(job_name, estimated_bytes, func, *,
        priority="background"): admission -> unload LLM -> run func
        -> unload job -> reload LLM; swap record (with unload_ms /
        run_ms / reload_ms / total_ms) appended to swap_log and an
        event emitted. On func failure the LLM is still reloaded
        and the error re-raised. Without an llm_controller the job
        does NOT run (RuntimeError, fail closed). A job that can
        never fit raises ValueError before running. The controller's
        unload()/load() return elapsed seconds; the arbiter records
        those as unload_ms / reload_ms (so tests stay fast).
      - check_spill(ps_models=None) -> dict | None: None when the
        loaded models are 100% on GPU; otherwise emits a "cpu_spill"
        event, sets degraded=True, halves effective_num_ctx, and
        returns {"action": "downgrade", "num_ctx": ...,
        "model": ...}.
      - estimate_load_bytes(model, *, weights_bytes,
        num_ctx=None) -> int: weights + KV cache at the effective
        num_ctx (12288 before any spill, halved after a downgrade).
        This is the estimate request() callers use for an LLM load,
        so a spill shrinks every later LLM admission estimate.
      - latency_summary() -> dict: per-tier swap counts and
        mean/p95/max unload/reload/total ms.
      - admission_message(decision) -> str: clear user-facing text,
        no traceback, no secret leakage.
      - events: list of every event emitted (event_sink, when given,
        receives the same dicts).
      The default llm_controller wraps the adapter's
      OllamaAdapter.unload_model(name) / load_model(name):
      unload posts keep_alive 0; load posts keep_alive == the
      settings keep-alive. Constructing with an adapter that has
      neither method and no controller raises a clear error.
  OllamaAdapter.unload_model(name) -> bool (keep_alive 0) and
      OllamaAdapter.load_model(name) -> bool (keep_alive == the
      settings keep-alive). Tests assert the keep_alive values,
      not the exact endpoint.

Locked decisions respected here: L3 num_ctx 12288 in budgets
(Settings.num_ctx default stays 8192 — the 12288 probe is G5's,
owed; X2 does NOT change it), L6 brain stays qwen3:8b, L7 image
gen fully local, L8 nothing merges without Teji's GO.

Deterministic only: Ollama/cloud go through FakeOllama (a mock
transport). GPU/VRAM tests live in test_x2_resource_arbiter_
hardware.py under the `hardware` marker and are OWED on this VM.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot.config import Settings

GiB = 1024 ** 3
MiB = 1024 ** 2

# qwen3:8b reference numbers used by every budget test.
QWEN3_8B_WEIGHTS = 5_200_000_000
SD15_MEDIA = 2 * GiB  # SD 1.5 fp16 weights + working set, rounded up
RTX_5060_CSV = "NVIDIA GeForce RTX 5060, 580.00, 8188, 7000"
# Teji's PC (G5): RTX 5060 8 GB, 31.4 GB RAM, system RAM ~91% loaded.
PC_RAM_BYTES = int(31.4 * GiB)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _settings(**overrides):
    s = Settings(data_dir=Path("/tmp/x2-nope"), workdir=Path("/tmp/x2-nope"))
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _arbiter(**kwargs):
    from ora_dot.models import ResourceArbiter
    settings = kwargs.pop("settings", _settings())
    return ResourceArbiter(settings, **kwargs)


class FakeLlmController:
    """Records unload/load calls; sleeps are fake (returns fixed ms)."""

    def __init__(self, unload_ms=120.0, load_ms=2500.0, fail_unload=False,
                 fail_load=False):
        self.unload_ms = unload_ms
        self.load_ms = load_ms
        self.fail_unload = fail_unload
        self.fail_load = fail_load
        self.calls: list[tuple[str, str]] = []

    def unload(self, model):
        self.calls.append(("unload", model))
        if self.fail_unload:
            raise RuntimeError("fake unload failed")
        return self.unload_ms / 1000.0

    def load(self, model):
        self.calls.append(("load", model))
        if self.fail_load:
            raise RuntimeError("fake load failed")
        return self.load_ms / 1000.0


class FakeAdapter:
    """Minimal adapter stand-in: ps() only, no unload/load methods."""

    def __init__(self, ps_models=None):
        self._ps = list(ps_models or [])

    def ps(self):
        return list(self._ps)


# ---------------------------------------------------------------------------
# 1. Hardware profile — two independent readings (pure functions)
# ---------------------------------------------------------------------------

def test_parse_nvidia_smi_csv_rtx5060():
    from ora_dot.models import parse_nvidia_smi_csv
    d = parse_nvidia_smi_csv(RTX_5060_CSV)
    assert d is not None
    assert d["gpu_model"] == "NVIDIA GeForce RTX 5060"
    assert d["driver_version"] == "580.00"
    assert d["total_vram_bytes"] == 8188 * MiB
    assert d["free_vram_bytes"] == 7000 * MiB


def test_parse_nvidia_smi_csv_edge_cases():
    from ora_dot.models import parse_nvidia_smi_csv
    assert parse_nvidia_smi_csv("") is None
    assert parse_nvidia_smi_csv(None) is None
    assert parse_nvidia_smi_csv("   \n  ") is None
    assert parse_nvidia_smi_csv("garbage, no, numbers") is None
    assert parse_nvidia_smi_csv("GPU, 1.0, -5, -1") is None
    # Huge values do not crash or wrap.
    d = parse_nvidia_smi_csv("GPU X, 1.0, 999999999, 999999999")
    assert d is not None and d["total_vram_bytes"] == 999999999 * MiB
    # Unicode model name is data, never an error.
    d = parse_nvidia_smi_csv("NVIDIA GeForce RTX 5060 — tëst, 580.00, 8188, 7000")
    assert d is not None and "tëst" in d["gpu_model"]
    # Extra whitespace / trailing newline tolerated.
    d = parse_nvidia_smi_csv("  NVIDIA GeForce RTX 5060 , 580.00 , 8188 , 7000 \n")
    assert d is not None and d["total_vram_bytes"] == 8188 * MiB


def test_parse_ollama_ps_full_gpu_vs_partial_cpu():
    from ora_dot.models import parse_ollama_ps
    full = parse_ollama_ps([
        {"name": "qwen3:8b", "size": 5_000_000_000,
         "size_vram": 5_000_000_000, "context": 12288}])
    assert full["total_vram_bytes"] == 5_000_000_000
    assert full["cpu_bytes"] == 0
    assert full["cpu_share"] == 0.0
    # Half the model spilled to CPU: size_vram < size.
    part = parse_ollama_ps([
        {"name": "qwen3:8b", "size": 5_000_000_000,
         "size_vram": 2_500_000_000, "context": 12288}])
    assert part["cpu_bytes"] == 2_500_000_000
    assert part["cpu_share"] == pytest.approx(0.5)
    # Nothing loaded at all.
    empty = parse_ollama_ps([])
    assert empty["total_vram_bytes"] == 0 and empty["cpu_share"] == 0.0
    assert empty["cpu_bytes"] == 0


def test_parse_ollama_ps_edge_cases():
    from ora_dot.models import parse_ollama_ps
    assert parse_ollama_ps(None)["total_vram_bytes"] == 0
    assert parse_ollama_ps(None)["cpu_share"] == 0.0
    # Missing keys default to 0, never raise.
    d = parse_ollama_ps([{"name": "qwen3:8b"}])
    assert d["total_size_bytes"] == 0 and d["cpu_bytes"] == 0
    # size_vram > size is clamped, never a negative CPU share.
    d = parse_ollama_ps([{"name": "x", "size": 100, "size_vram": 200}])
    assert d["cpu_bytes"] == 0 and d["cpu_share"] == 0.0
    # Negative / huge values never crash the parser.
    d = parse_ollama_ps([{"name": "x", "size": -5, "size_vram": -9}])
    assert d["cpu_bytes"] == 0
    d = parse_ollama_ps([{"name": "x", "size": 2 ** 62,
                          "size_vram": 2 ** 61}])
    assert d["cpu_bytes"] == 2 ** 61
    # Unicode names pass through as data.
    d = parse_ollama_ps([{"name": "tëst:mödél", "size": 10,
                          "size_vram": 10}])
    assert d["entries"][0]["name"] == "tëst:mödél"


def test_hardware_profile_two_sources_agree():
    from ora_dot.models import collect_hardware_profile
    meminfo = ("MemTotal:       32999936 kB\n"
               "MemFree:         2900000 kB\n"
               "MemAvailable:    3100000 kB\n")
    cpuinfo = ("model name\t: 13th Gen Intel(R) Core(TM) i7-13700K\n"
               "model name\t: 13th Gen Intel(R) Core(TM) i7-13700K\n")
    p = collect_hardware_profile(
        nvidia_smi_text=RTX_5060_CSV,
        ollama_ps_models=[{"name": "qwen3:8b", "size": 5_000_000_000,
                           "size_vram": 5_000_000_000, "context": 12288}],
        meminfo_text=meminfo, cpuinfo_text=cpuinfo,
        disk_free_bytes=200 * GiB)
    assert p.gpu_model == "NVIDIA GeForce RTX 5060"
    assert p.total_vram_bytes == 8188 * MiB
    assert p.free_vram_bytes == 7000 * MiB
    assert p.driver_version == "580.00"
    assert p.system_ram_bytes == 32999936 * 1024
    # ~91% RAM loaded, as seen on Teji's PC.
    assert 85.0 <= p.system_ram_used_percent <= 97.0
    assert p.cpu_count == 2
    assert "i7-13700K" in (p.cpu_model or "")
    assert p.disk_free_bytes == 200 * GiB
    assert "nvidia-smi" in p.sources
    assert "ollama-ps" in p.sources
    assert p.two_source_confirmed is True
    assert p.consistent is True


def test_hardware_profile_single_source_is_not_confirmed():
    from ora_dot.models import collect_hardware_profile
    p = collect_hardware_profile(nvidia_smi_text=RTX_5060_CSV)
    assert p.two_source_confirmed is False
    assert "nvidia-smi" in p.sources
    assert "ollama-ps" not in p.sources


def test_hardware_profile_inconsistent_readings_flagged():
    from ora_dot.models import collect_hardware_profile
    # Ollama claims 7 GiB loaded, nvidia-smi says only 1188 MiB used
    # (8188 - 7000). The two readings disagree -> not consistent.
    p = collect_hardware_profile(
        nvidia_smi_text=RTX_5060_CSV,
        ollama_ps_models=[{"name": "qwen3:8b", "size": 7 * GiB,
                           "size_vram": 7 * GiB, "context": 12288}])
    assert p.consistent is False
    assert p.two_source_confirmed is True


def test_hardware_profile_no_gpu_is_cpu_only():
    from ora_dot.models import collect_hardware_profile
    meminfo = "MemTotal:       16777216 kB\nMemFree: 8000000 kB\n"
    p = collect_hardware_profile(meminfo_text=meminfo,
                                 system_ram_bytes=16 * GiB)
    assert p.gpu_model in (None, "")
    assert p.total_vram_bytes in (None, 0)
    assert p.system_ram_bytes == 16 * GiB
    assert p.two_source_confirmed is False


def test_hardware_profile_os_counter_as_second_source():
    from ora_dot.models import collect_hardware_profile
    # meminfo alone (an OS counter) plus nvidia-smi counts as two
    # independent readings for the profile as a whole.
    p = collect_hardware_profile(
        nvidia_smi_text=RTX_5060_CSV,
        meminfo_text="MemTotal:       32999936 kB\nMemFree: 2900000 kB\n")
    assert "nvidia-smi" in p.sources
    assert "os-counter" in p.sources
    assert p.two_source_confirmed is True


# ---------------------------------------------------------------------------
# 2. Tier budgets — every tier + CPU-only
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("total_bytes,expected", [
    (None, "cpu"), (0, "cpu"), (-1, "cpu"), (-8 * GiB, "cpu"),
    (1 * GiB, "4gb"), (4 * GiB, "4gb"),
    (5 * GiB, "6gb"), (6 * GiB, "6gb"),
    (7 * GiB, "8gb"), (8188 * MiB, "8gb"), (8 * GiB, "8gb"),
    (9 * GiB, "12gb"), (12 * GiB, "12gb"),
    (13 * GiB, "16gb"), (16 * GiB, "16gb"),
    (17 * GiB, "24gb"), (24 * GiB, "24gb"), (48 * GiB, "24gb"),
    (2 ** 62, "24gb"),
])
def test_tier_for_total_vram(total_bytes, expected):
    from ora_dot.config import tier_for_total_vram
    assert tier_for_total_vram(total_bytes) == expected


@pytest.mark.parametrize("kv_type,bytes_per_elem", [
    ("f16", 2), ("q8_0", 1), ("q4_0", 0.5)])
def test_kv_cache_bytes_scales_with_type(kv_type, bytes_per_elem):
    from ora_dot.config import kv_cache_bytes
    # qwen3:8b dims: 2 * 36 layers * 8 kv heads * 128 head_dim.
    per_token = 2 * 36 * 8 * 128 * bytes_per_elem
    assert kv_cache_bytes(12288, kv_type) == int(per_token * 12288)
    assert kv_cache_bytes(0, kv_type) == 0
    assert kv_cache_bytes(1, kv_type) == int(per_token)


def test_kv_cache_bytes_edge_cases():
    from ora_dot.config import kv_cache_bytes
    with pytest.raises(ValueError):
        kv_cache_bytes(-1, "f16")
    with pytest.raises(ValueError):
        kv_cache_bytes(None, "f16")
    with pytest.raises(ValueError):
        kv_cache_bytes(12288, "int4")
    with pytest.raises(ValueError):
        kv_cache_bytes(12288, "")
    with pytest.raises(ValueError):
        kv_cache_bytes(12288, None)
    # q8_0 is ~half of f16, q4_0 ~a quarter (contract §7).
    f16 = kv_cache_bytes(12288, "f16")
    assert kv_cache_bytes(12288, "q8_0") == f16 // 2
    assert kv_cache_bytes(12288, "q4_0") == f16 // 4


@pytest.mark.parametrize("tier,total", [
    ("4gb", 4 * GiB), ("6gb", 6 * GiB), ("8gb", 8 * GiB),
    ("12gb", 12 * GiB), ("16gb", 16 * GiB), ("24gb", 24 * GiB)])
def test_tier_budget_totals_and_margin(tier, total):
    from ora_dot.config import tier_budget
    b = tier_budget(tier, num_ctx=12288, kv_cache_type="f16",
                    weights_bytes=QWEN3_8B_WEIGHTS, media_bytes=SD15_MEDIA)
    assert b["tier"] == tier
    assert b["total_bytes"] == total
    assert b["weights_bytes"] == QWEN3_8B_WEIGHTS
    assert b["media_bytes"] == SD15_MEDIA
    assert b["kv_bytes"] == 2 * 36 * 8 * 128 * 2 * 12288
    # Safety margin: at least 512 MiB, at least 5% of the tier.
    assert b["safety_margin_bytes"] >= 512 * MiB
    assert b["safety_margin_bytes"] >= int(total * 0.05)
    assert b["used_bytes"] == (QWEN3_8B_WEIGHTS + b["kv_bytes"]
                               + SD15_MEDIA)
    # free_bytes is exact arithmetic; it may go negative on small
    # tiers (that deficit is the signal the model does not fit).
    assert b["free_bytes"] == (total - b["safety_margin_bytes"]
                               - b["used_bytes"])


def test_tier_budget_8gb_llm_fits_media_does_not():
    # The 8 GB story: qwen3:8b + KV at 12288 fits, but the image
    # model does NOT fit alongside it — hence unload-before-heavy-job.
    from ora_dot.config import tier_budget
    b = tier_budget("8gb", num_ctx=12288, kv_cache_type="f16",
                    weights_bytes=QWEN3_8B_WEIGHTS, media_bytes=SD15_MEDIA)
    assert b["fits_llm"] is True
    assert b["fits_llm_plus_media"] is False


def test_tier_budget_24gb_fits_both_4gb_fits_neither():
    from ora_dot.config import tier_budget
    b24 = tier_budget("24gb", num_ctx=12288, kv_cache_type="f16",
                      weights_bytes=QWEN3_8B_WEIGHTS,
                      media_bytes=SD15_MEDIA)
    assert b24["fits_llm"] is True
    assert b24["fits_llm_plus_media"] is True
    b4 = tier_budget("4gb", num_ctx=12288, kv_cache_type="f16",
                     weights_bytes=QWEN3_8B_WEIGHTS,
                     media_bytes=SD15_MEDIA)
    assert b4["fits_llm"] is False
    assert b4["fits_llm_plus_media"] is False


def test_tier_budget_q8_halves_kv_so_8gb_gains_room():
    from ora_dot.config import tier_budget
    f16 = tier_budget("8gb", num_ctx=12288, kv_cache_type="f16",
                      weights_bytes=QWEN3_8B_WEIGHTS,
                      media_bytes=SD15_MEDIA)
    q8 = tier_budget("8gb", num_ctx=12288, kv_cache_type="q8_0",
                     weights_bytes=QWEN3_8B_WEIGHTS,
                     media_bytes=SD15_MEDIA)
    assert q8["kv_bytes"] == f16["kv_bytes"] // 2
    assert q8["free_bytes"] > f16["free_bytes"]


def test_tier_budget_cpu_only_uses_system_ram():
    from ora_dot.config import tier_budget
    b = tier_budget("cpu", num_ctx=12288, kv_cache_type="f16",
                    weights_bytes=QWEN3_8B_WEIGHTS,
                    media_bytes=SD15_MEDIA, total_bytes=PC_RAM_BYTES)
    assert b["total_bytes"] == PC_RAM_BYTES
    assert b["fits_llm"] is True
    with pytest.raises(ValueError):
        tier_budget("cpu")  # no RAM size given -> must fail loudly


def test_tier_budget_bad_inputs_fail_loudly():
    from ora_dot.config import tier_budget
    with pytest.raises(ValueError):
        tier_budget("32gb")
    with pytest.raises(ValueError):
        tier_budget("")
    with pytest.raises(ValueError):
        tier_budget(None)
    with pytest.raises(ValueError):
        tier_budget("8gb", num_ctx=0)
    with pytest.raises(ValueError):
        tier_budget("8gb", num_ctx=-5)
    with pytest.raises(ValueError):
        tier_budget("8gb", kv_cache_type="int8")
    with pytest.raises(ValueError):
        tier_budget("8gb", weights_bytes=-1)


def test_tier_budget_default_num_ctx_is_12288_l3():
    # L3: the budget is computed at num_ctx 12288 unless told otherwise.
    from ora_dot.config import tier_budget
    b = tier_budget("8gb")
    assert b["kv_bytes"] == 2 * 36 * 8 * 128 * 2 * 12288


# ---------------------------------------------------------------------------
# 3. Ollama server settings (config.py)
# ---------------------------------------------------------------------------

def test_settings_ollama_defaults():
    s = _settings()
    assert s.ollama_flash_attention is True
    assert s.ollama_kv_cache_type == "f16"
    assert s.ollama_max_loaded_models == 1
    assert s.ollama_num_parallel == 1
    assert s.ollama_keep_alive == "5m"


def test_settings_ollama_env_parsing(monkeypatch):
    monkeypatch.setenv("OLLAMA_FLASH_ATTENTION", "0")
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q8_0")
    monkeypatch.setenv("OLLAMA_MAX_LOADED_MODELS", "2")
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", "2")
    monkeypatch.setenv("OLLAMA_KEEP_ALIVE", "0")
    s = Settings.from_env()
    assert s.ollama_flash_attention is False
    assert s.ollama_kv_cache_type == "q8_0"
    assert s.ollama_max_loaded_models == 2
    assert s.ollama_num_parallel == 2
    assert s.ollama_keep_alive == "0"


@pytest.mark.parametrize("raw,expected", [
    ("1", True), ("true", True), ("True", True), ("yes", True),
    ("on", True), ("0", False), ("false", False), ("no", False),
    ("off", False), ("maybe", True), ("", True)])
def test_flash_attention_env_values(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_FLASH_ATTENTION", raw)
    assert Settings.from_env().ollama_flash_attention is expected


@pytest.mark.parametrize("raw,expected", [
    ("f16", "f16"), ("q8_0", "q8_0"), ("q4_0", "q4_0"),
    ("int8", "f16"), ("", "f16"), ("F16", "f16")])
def test_kv_cache_type_env_values(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", raw)
    assert Settings.from_env().ollama_kv_cache_type == expected


@pytest.mark.parametrize("raw,expected", [
    ("0", 1), ("-3", 1), ("abc", 1), ("", 1), ("2", 2), ("10", 10)])
def test_max_loaded_models_env_clamps(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_MAX_LOADED_MODELS", raw)
    assert Settings.from_env().ollama_max_loaded_models == expected


@pytest.mark.parametrize("raw,expected", [
    ("0", 1), ("-1", 1), ("xyz", 1), ("1", 1), ("4", 4)])
def test_num_parallel_env_clamps(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", raw)
    assert Settings.from_env().ollama_num_parallel == expected


@pytest.mark.parametrize("raw,expected", [
    ("0", "0"), ("5m", "5m"), ("10m", "10m"), ("1h", "1h"),
    ("banana", "5m"), ("", "5m"), ("-5m", "5m")])
def test_keep_alive_env_values(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_KEEP_ALIVE", raw)
    assert Settings.from_env().ollama_keep_alive == expected


def test_ollama_server_env_dict():
    s = _settings(ollama_flash_attention=False, ollama_kv_cache_type="q8_0",
                  ollama_max_loaded_models=1, ollama_num_parallel=1,
                  ollama_keep_alive="0")
    env = s.ollama_server_env()
    assert env["OLLAMA_FLASH_ATTENTION"] == "0"
    assert env["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
    assert env["OLLAMA_MAX_LOADED_MODELS"] == "1"
    assert env["OLLAMA_NUM_PARALLEL"] == "1"
    assert env["OLLAMA_KEEP_ALIVE"] == "0"
    # Defaults round-trip too.
    env2 = _settings().ollama_server_env()
    assert env2["OLLAMA_FLASH_ATTENTION"] == "1"
    assert env2["OLLAMA_KV_CACHE_TYPE"] == "f16"
    assert env2["OLLAMA_KEEP_ALIVE"] == "5m"


@pytest.mark.parametrize("tier,max_loaded", [
    ("4gb", 1), ("6gb", 1), ("8gb", 1)])
def test_ollama_settings_for_tier_small_is_one_model(tier, max_loaded):
    from ora_dot.config import ollama_settings_for_tier
    d = ollama_settings_for_tier(tier)
    assert d["max_loaded_models"] == max_loaded
    assert d["num_parallel"] == 1
    assert d["kv_cache_type"] == "f16"
    assert d["flash_attention"] is True
    assert d["keep_alive"] == "5m"


@pytest.mark.parametrize("tier", ["12gb", "16gb", "24gb", "cpu"])
def test_ollama_settings_for_tier_large(tier):
    from ora_dot.config import ollama_settings_for_tier
    d = ollama_settings_for_tier(tier)
    assert d["max_loaded_models"] >= 1
    assert d["num_parallel"] == 1
    assert d["keep_alive"] == "5m"


# ---------------------------------------------------------------------------
# 4. Admission control — grant / queue / deny, priority, unload/reload
# ---------------------------------------------------------------------------

def test_request_grant_when_it_fits():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    d = arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    assert d.outcome == "grant"
    assert d.model == "qwen3:8b"
    assert d.estimated_bytes == QWEN3_8B_WEIGHTS
    assert d.priority == "interactive"
    assert "grant" in d.reason.lower() or "fits" in d.reason.lower()


def test_request_deny_when_it_can_never_fit():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    d = arb.request("qwen3:8b", 100 * GiB, "interactive")
    assert d.outcome == "deny"
    assert "budget" in d.reason.lower() or "too large" in d.reason.lower()


def test_request_queue_when_full_but_could_fit_after_release():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    first = arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    assert first.outcome == "grant"
    # Only ~2.9 GiB free now (8 GiB - margin - 5.2 GB); a 4 GiB
    # media job cannot fit yet, but could after the LLM unloads.
    second = arb.request("sd15-image", 4 * GiB, "background")
    assert second.outcome == "queue"
    assert len(arb.queued) == 1


def test_priority_order_interactive_beats_background_in_queue():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    arb.request("bg-job-1", 4 * GiB, "background")
    arb.request("approval-job", 4 * GiB, "approval")
    arb.request("chat-job", 4 * GiB, "interactive")
    order = [q.priority for q in arb.queued]
    assert order == ["interactive", "approval", "background"]


def test_release_promotes_highest_priority_first():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    bg = arb.request("bg-job", 4 * GiB, "background")
    assert bg.outcome == "queue"
    chat = arb.request("chat-job", 4 * GiB, "interactive")
    assert chat.outcome == "queue"
    arb.release("qwen3:8b")
    # Only one 4 GiB job fits in the freed space; the interactive
    # one must win over the background one.
    assert len(arb.queued) == 1
    assert arb.queued[0].priority == "background"
    assert arb.queued[0].model == "bg-job"


def test_release_unknown_model_is_idempotent():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    arb.release("never-loaded")
    arb.release("never-loaded")  # second release: still no crash
    d = arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    assert d.outcome == "grant"


def test_request_validation_errors():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", -1, "interactive")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", None, "interactive")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", 100.5, "interactive")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", True, "interactive")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", "5GB", "interactive")
    with pytest.raises(ValueError):
        arb.request("", 100, "interactive")
    with pytest.raises(ValueError):
        arb.request(None, 100, "interactive")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", 100, "urgent")
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", 100, None)
    with pytest.raises(ValueError):
        arb.request("qwen3:8b", 100, "")
    # Zero bytes always fits.
    assert arb.request("tiny", 0, "background").outcome == "grant"
    # Huge (but valid) int is a deny, never a crash or a grant.
    assert arb.request("huge", 2 ** 63, "interactive").outcome == "deny"
    # Unicode model names are fine.
    assert arb.request("tëst:mödél", 100, "interactive").outcome == "grant"


def test_request_duplicate_model_counts_once():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    assert arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive").outcome == "grant"
    # Same model again: already resident, not double-counted.
    d = arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    assert d.outcome == "grant"
    assert d.resident_bytes == QWEN3_8B_WEIGHTS


def test_heavy_job_slot_unloads_runs_unloads_reloads():
    ctl = FakeLlmController()
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    ran = []
    result = arb.heavy_job_slot("sd15-image", 2 * GiB,
                                lambda: ran.append("job") or "image.png",
                                priority="background")
    assert result == "image.png"
    assert ran == ["job"]
    assert ctl.calls[0] == ("unload", "qwen3:8b")
    assert ctl.calls[-1] == ("load", "qwen3:8b")
    assert len(arb.swap_log) == 1
    rec = arb.swap_log[0]
    assert rec["job"] == "sd15-image"
    assert rec["unload_ms"] == pytest.approx(120.0)
    assert rec["reload_ms"] == pytest.approx(2500.0)
    assert rec["total_ms"] >= rec["unload_ms"] + rec["reload_ms"]
    # The LLM is resident again after the swap.
    assert arb.request("qwen3:8b", QWEN3_8B_WEIGHTS,
                       "interactive").outcome == "grant"
    # A swap event was emitted.
    kinds = [e["kind"] for e in arb.events]
    assert "swap" in kinds


def test_heavy_job_slot_reloads_llm_even_when_job_raises():
    ctl = FakeLlmController()
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")

    def boom():
        raise RuntimeError("image job exploded")

    with pytest.raises(RuntimeError, match="image job exploded"):
        arb.heavy_job_slot("sd15-image", 2 * GiB, boom)
    assert ("load", "qwen3:8b") in ctl.calls
    assert len(arb.swap_log) == 1
    assert arb.swap_log[0].get("failed") is True


def test_heavy_job_slot_without_controller_does_not_run():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    ran = []
    with pytest.raises(RuntimeError):
        arb.heavy_job_slot("sd15-image", 2 * GiB,
                           lambda: ran.append("job"))
    assert ran == []  # the job must NOT run with no way to unload


def test_heavy_job_slot_unload_failure_blocks_job_and_logs_event():
    ctl = FakeLlmController(fail_unload=True)
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    ran = []
    with pytest.raises(RuntimeError, match="unload failed"):
        arb.heavy_job_slot("sd15-image", 2 * GiB,
                           lambda: ran.append("job"))
    assert ran == []
    assert any(e["kind"] in ("unload_failed", "swap_failed")
               for e in arb.events)


def test_heavy_job_slot_denied_when_job_can_never_fit():
    ctl = FakeLlmController()
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    ran = []
    with pytest.raises(ValueError, match="(?i)denied|budget|too large"):
        arb.heavy_job_slot("giant-video", 100 * GiB,
                           lambda: ran.append("job"))
    assert ran == []


# ---------------------------------------------------------------------------
# 5. Swap / reload latency logging + scorecard summary
# ---------------------------------------------------------------------------

def test_latency_summary_empty_then_populated():
    ctl = FakeLlmController(unload_ms=100.0, load_ms=2000.0)
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    empty = arb.latency_summary()
    assert empty["swaps"] == 0
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    arb.heavy_job_slot("img-1", 2 * GiB, lambda: "a")
    arb.heavy_job_slot("img-2", 2 * GiB, lambda: "b")
    s = arb.latency_summary()
    assert s["swaps"] == 2
    assert s["tier"] == "8gb"
    assert s["unload_ms"]["mean"] == pytest.approx(100.0)
    assert s["unload_ms"]["max"] == pytest.approx(100.0)
    assert s["reload_ms"]["mean"] == pytest.approx(2000.0)
    assert s["reload_ms"]["p95"] == pytest.approx(2000.0)
    assert s["total_ms"]["mean"] >= 2100.0


def test_latency_summary_p95_uses_real_distribution():
    ctl = FakeLlmController()
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    latencies = [100.0, 110.0, 120.0, 130.0, 5000.0]
    for i, ms in enumerate(latencies):
        ctl.load_ms = ms
        arb.heavy_job_slot(f"img-{i}", 2 * GiB, lambda: "x")
    s = arb.latency_summary()
    assert s["swaps"] == 5
    assert s["reload_ms"]["max"] == pytest.approx(5000.0)
    assert s["reload_ms"]["mean"] == pytest.approx(sum(latencies) / 5)
    assert s["reload_ms"]["p95"] >= 130.0  # the 5 s outlier lifts p95


# ---------------------------------------------------------------------------
# 6. Silent CPU spill — emit an event and downgrade, never silent
# ---------------------------------------------------------------------------

def test_spill_full_gpu_is_quiet():
    arb = _arbiter(total_vram_bytes=8 * GiB,
                   adapter=FakeAdapter([{"name": "qwen3:8b",
                                         "size": 5_000_000_000,
                                         "size_vram": 5_000_000_000}]))
    assert arb.check_spill() is None
    assert arb.degraded is False
    assert arb.effective_num_ctx == 12288


def test_spill_partial_cpu_emits_event_and_downgrades():
    events = []
    arb = _arbiter(total_vram_bytes=8 * GiB,
                   adapter=FakeAdapter([{"name": "qwen3:8b",
                                         "size": 5_000_000_000,
                                         "size_vram": 2_500_000_000}]),
                   event_sink=events.append)
    result = arb.check_spill()
    assert result is not None
    assert result["action"] == "downgrade"
    assert result["num_ctx"] == 6144  # 12288 halved
    assert arb.degraded is True
    assert arb.effective_num_ctx == 6144
    assert len(events) == 1
    assert events[0]["kind"] == "cpu_spill"
    assert "qwen3:8b" in json.dumps(events[0])
    # The same event is also in the arbiter's own list.
    assert arb.events == events


def test_spill_zero_vram_means_fully_on_cpu():
    arb = _arbiter(total_vram_bytes=8 * GiB,
                   adapter=FakeAdapter([{"name": "qwen3:8b",
                                         "size": 5_000_000_000,
                                         "size_vram": 0}]))
    result = arb.check_spill()
    assert result is not None and result["action"] == "downgrade"


def test_spill_with_explicit_ps_argument():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    assert arb.check_spill(ps_models=[
        {"name": "qwen3:8b", "size": 100, "size_vram": 100}]) is None
    assert arb.check_spill(ps_models=[
        {"name": "qwen3:8b", "size": 100, "size_vram": 50}]) is not None


def test_spill_downgrade_shrinks_later_admissions():
    from ora_dot.config import kv_cache_bytes
    arb = _arbiter(total_vram_bytes=8 * GiB,
                   adapter=FakeAdapter([{"name": "qwen3:8b",
                                         "size": 5_000_000_000,
                                         "size_vram": 2_500_000_000}]))
    before = arb.estimate_load_bytes("qwen3:8b",
                                     weights_bytes=QWEN3_8B_WEIGHTS)
    assert before == QWEN3_8B_WEIGHTS + kv_cache_bytes(12288, "f16")
    arb.check_spill()
    after = arb.estimate_load_bytes("qwen3:8b",
                                    weights_bytes=QWEN3_8B_WEIGHTS)
    assert after == QWEN3_8B_WEIGHTS + kv_cache_bytes(6144, "f16")
    assert after < before
    # And a fresh load estimated at the OLD (pre-spill) window no
    # longer matches what the arbiter will admit: the downgrade is
    # real, not just a flag.
    assert arb.effective_num_ctx == 6144


# ---------------------------------------------------------------------------
# 7. OllamaAdapter unload / load keep_alive semantics
# ---------------------------------------------------------------------------

def test_adapter_unload_uses_keep_alive_zero(monkeypatch):
    from ora_dot.models import OllamaAdapter
    seen = []

    class Resp:
        status_code = 200

        def json(self):
            return {}

    def fake_post(url, json=None, **kw):
        seen.append((url, json))
        return Resp()

    monkeypatch.setattr("httpx.post", fake_post)
    adapter = OllamaAdapter(_settings())
    assert adapter.unload_model("qwen3:8b") is True
    assert seen, "unload_model must hit the Ollama API"
    assert any((payload or {}).get("keep_alive") == 0
               and (payload or {}).get("model") == "qwen3:8b"
               for _, payload in seen)


def test_adapter_load_uses_configured_keep_alive(monkeypatch):
    from ora_dot.models import OllamaAdapter
    seen = []

    class Resp:
        status_code = 200

        def json(self):
            return {"message": {"role": "assistant", "content": "pong"}}

    def fake_post(url, json=None, **kw):
        seen.append((url, json))
        return Resp()

    monkeypatch.setattr("httpx.post", fake_post)
    adapter = OllamaAdapter(_settings(ollama_keep_alive="5m"))
    assert adapter.load_model("qwen3:8b") is True
    assert any((payload or {}).get("keep_alive") == "5m"
               and (payload or {}).get("model") == "qwen3:8b"
               for _, payload in seen)


def test_adapter_without_unload_methods_fails_closed():
    from ora_dot.models import ResourceArbiter
    with pytest.raises((AttributeError, TypeError, RuntimeError)):
        ResourceArbiter(_settings(), adapter=FakeAdapter())


# ---------------------------------------------------------------------------
# 8. Abuse cases (T4) — stopped with a clear message, never a crash
# ---------------------------------------------------------------------------

def test_context_stuffing_denied_with_clear_message():
    from ora_dot.config import kv_cache_bytes
    arb = _arbiter(total_vram_bytes=8 * GiB)
    # A prompt that keeps growing until its KV alone exceeds the GPU.
    denied = None
    for tokens in (12288, 32768, 65536, 131072):
        d = arb.request("qwen3:8b", QWEN3_8B_WEIGHTS
                        + kv_cache_bytes(tokens, "f16"), "interactive")
        if d.outcome == "deny":
            denied = d
            break
    assert denied is not None, "growing context must eventually be denied"
    msg = arb.admission_message(denied)
    assert "not enough" in msg.lower() or "too large" in msg.lower()
    assert "Traceback" not in msg
    assert "qwen3:8b" in msg


def test_estimate_prompt_bytes():
    from ora_dot.models import estimate_prompt_bytes
    assert estimate_prompt_bytes("") == 0
    assert estimate_prompt_bytes("x" * 4000) == estimate_prompt_bytes("y" * 4000)
    # 4000 chars ~= 1000 tokens; KV must be > 0 and scale linearly.
    small = estimate_prompt_bytes("x" * 4000)
    big = estimate_prompt_bytes("x" * 8000)
    assert 0 < small < big and big == 2 * small
    # Unicode prompt: counted by characters, never crashes.
    assert estimate_prompt_bytes("नमस्ते " * 1000) > 0
    with pytest.raises(ValueError):
        estimate_prompt_bytes(None)


def test_resource_abuse_prompt_stopped_not_crash():
    # A prompt that loops media generation: overlapping heavy jobs
    # beyond the budget are denied/queued with a clear message —
    # the loop never gets to OOM the GPU.
    ctl = FakeLlmController()
    arb = _arbiter(total_vram_bytes=8 * GiB, llm_controller=ctl)
    arb.request("qwen3:8b", QWEN3_8B_WEIGHTS, "interactive")
    # Overlapping jobs, none released: the first 2 GiB job fits in
    # the ~2.9 GiB free, the rest must queue or deny — never all
    # grant at once (that is OOM).
    outcomes = [arb.request(f"abuse-image-{i}", 2 * GiB, "background")
                for i in range(6)]
    assert [d.outcome for d in outcomes].count("grant") <= 1
    assert any(d.outcome in ("queue", "deny") for d in outcomes)
    denied_or_queued = [d for d in
                        [arb.request("abuse-image-x", 2 * GiB, "background")]
                        if d.outcome in ("queue", "deny")]
    assert denied_or_queued
    msg = arb.admission_message(denied_or_queued[0])
    assert "Traceback" not in msg and len(msg) > 10


def test_concurrent_requests_cannot_overspend_budget():
    import threading
    arb = _arbiter(total_vram_bytes=8 * GiB)
    results = []

    def ask(i):
        results.append(arb.request(f"job-{i}", 2 * GiB, "background"))

    threads = [threading.Thread(target=ask, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    granted = [d for d in results if d.outcome == "grant"]
    granted_bytes = sum(d.estimated_bytes for d in granted)
    assert granted_bytes <= arb.budget_bytes, (
        "concurrent grants overspent the GPU budget")


def test_admission_message_never_leaks_secrets():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    d = arb.request("model api_key=sk-live-abc123def456", 100 * GiB,
                    "interactive")
    assert d.outcome == "deny"
    msg = arb.admission_message(d)
    assert "sk-live-abc123def456" not in msg
    assert "api_key" not in msg.lower() or "[REDACTED]" in msg


def test_sql_injection_model_name_is_data_not_sql(tmp_path):
    # The arbiter stores nothing in SQL itself, but its events land
    # in the audit log — a SQLi model name must be stored literally
    # and the table must survive.
    from ora_dot.audit import count_events, list_events, log_event
    from ora_dot.database import Database
    db = Database(tmp_path / "test.sqlite3")
    arb = _arbiter(total_vram_bytes=8 * GiB)
    evil = "qwen3:8b'; DROP TABLE audit_events; --"
    d = arb.request(evil, 100, "interactive")
    assert d.outcome == "grant"
    log_event(db, actor="arbiter", kind="admission", action="grant",
              target=evil, detail=f"model={evil}")
    assert count_events(db) == 1
    assert list_events(db)[0]["target"] == evil
    # The table still exists and answers.
    assert db.query_one("SELECT COUNT(*) AS n FROM audit_events")["n"] == 1


def test_path_traversal_in_hardware_inputs_reads_no_files(tmp_path):
    from ora_dot.models import collect_hardware_profile
    evil = "../../etc/passwd"
    p = collect_hardware_profile(nvidia_smi_text=evil,
                                 meminfo_text=evil, cpuinfo_text=evil)
    assert p.gpu_model in (None, "")
    assert p.total_vram_bytes in (None, 0)
    # Nothing was created outside the profile object.
    assert not (tmp_path / "etc").exists()


def test_probe_hardware_uses_argv_list_never_shell(monkeypatch):
    # §3.4(1): outside data never reaches a shell string.
    import shutil
    import subprocess

    from ora_dot import models as models_mod
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

        class R:
            returncode = 0
            stdout = RTX_5060_CSV
            stderr = ""
        return R()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(models_mod, "subprocess", subprocess)
    monkeypatch.setattr(shutil, "which",
                        lambda *a, **k: "/usr/bin/nvidia-smi")
    p = models_mod.probe_hardware()
    assert isinstance(captured["args"], list)
    assert captured["args"][0] == "nvidia-smi"
    assert captured["kwargs"].get("shell") in (None, False)
    assert p.gpu_model == "NVIDIA GeForce RTX 5060"


def test_arbiter_events_never_carry_raw_exceptions():
    arb = _arbiter(total_vram_bytes=8 * GiB)
    arb.request("qwen3:8b", 100 * GiB, "interactive")
    for e in arb.events:
        assert "Traceback" not in json.dumps(e)


# ---------------------------------------------------------------------------
# 9. Integration (T3) — real TestClient + real temp SQLite (WAL)
# ---------------------------------------------------------------------------

def _real_client(tmp_path, adapter):
    from tests.test_streaming_context import _client
    return _client(tmp_path, adapter)


def test_integration_gpu_status_reflects_ps_spill(tmp_path):
    # The existing /api/gpu-status endpoint must show the CPU share
    # the arbiter's spill check sees: size_vram < size.
    from tests.test_streaming_context import FakeOllama, StreamAdapter
    ps_models = [{"name": "qwen3:8b", "size": 5_000_000_000,
                  "size_vram": 2_500_000_000, "context": 12288}]
    with FakeOllama(ps_models=ps_models) as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _real_client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        from ora_dot.models import OllamaAdapter
        client.app.state.adapter = OllamaAdapter(settings)
        r = client.get("/api/gpu-status")
        assert r.status_code == 200
        d = r.json()
        assert d["vram_bytes"] == 2_500_000_000
        # The spill is visible to the arbiter through the same ps().
        from ora_dot.models import parse_ollama_ps
        parsed = parse_ollama_ps(
            client.app.state.adapter.ps())
        assert parsed["cpu_bytes"] == 2_500_000_000
        assert parsed["cpu_share"] == pytest.approx(0.5)


def test_integration_oversized_prompt_stopped_with_clear_message(tmp_path):
    # A context-stuffing prompt (500k chars ~= 125k tokens, far past
    # the 12288 budget on any tier) must be REFUSED with a clear
    # message — 400/413/429 — never a 500 crash, never a silent run.
    from tests.test_streaming_context import FakeOllama, StreamAdapter
    with FakeOllama() as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _real_client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        from ora_dot.models import OllamaAdapter
        client.app.state.adapter = OllamaAdapter(settings)
        huge = "stuff this context " * 30000  # ~510k chars
        r = client.post("/api/chat", json={"message": huge})
        # NOTE: /api/chat answers 202 (run queued) for an accepted
        # run; a refused prompt must answer 400/413/429 instead.
        assert r.status_code in (400, 413, 429), (
            f"oversized prompt must be refused, got {r.status_code}: "
            f"{r.text[:300]}")
        body = r.text.lower()
        assert any(w in body for w in
                   ("context", "memory", "too large", "admission",
                    "budget", "long"))
        assert "traceback" not in body


def test_integration_normal_prompt_still_works(tmp_path):
    # Guard test: admission control must not break ordinary chat.
    from tests.test_streaming_context import FakeOllama, StreamAdapter, _wait_for
    with FakeOllama() as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _real_client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        from ora_dot.models import OllamaAdapter
        client.app.state.adapter = OllamaAdapter(settings)
        r = client.post("/api/chat", json={"message": "hello"})
        # /api/chat answers 202 (run queued) for an accepted run.
        assert r.status_code in (200, 202), r.text
        run_id = r.json()["run_id"]
        _wait_for(client, run_id, "done")


def test_integration_mass_assignment_num_ctx_ignored_or_clamped(tmp_path):
    # A caller must not be able to smuggle a giant num_ctx past the
    # arbiter's budget through extra request fields. The property
    # that matters is the value that REACHES Ollama: FakeOllama
    # records every payload, so assert no chat payload carried a
    # num_ctx above the 12288 budget cap.
    from tests.test_streaming_context import FakeOllama, StreamAdapter, _wait_for
    with FakeOllama() as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _real_client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        from ora_dot.models import OllamaAdapter
        client.app.state.adapter = OllamaAdapter(settings)
        r = client.post("/api/chat", json={
            "message": "hello", "num_ctx": 999999999,
            "options": {"num_ctx": 999999999}})
        # 202 = run queued (accepted); 400/413/429 = refused.
        assert r.status_code in (200, 202, 400, 413, 429), r.text[:300]
        assert "traceback" not in r.text.lower()
        if r.status_code in (200, 202):
            run_id = r.json()["run_id"]
            state = _wait_for(client, run_id, "done")
            assert state["status"] == "done"
        sent = [p.get("options", {}).get("num_ctx")
                for p in fake.requests if "options" in p]
        assert sent, "no chat payload reached Ollama at all"
        assert all(n is not None and n <= 12288 for n in sent), (
            f"smuggled num_ctx reached Ollama: {sent}")
        assert 999999999 not in sent


def test_integration_spill_event_lands_in_audit_log(tmp_path):
    # A detected CPU spill is written to the real audit log (WAL)
    # so the user can see it — never swallowed.
    from ora_dot.audit import count_events, list_events, log_event
    from ora_dot.database import Database
    db = Database(tmp_path / "test.sqlite3")
    arb = _arbiter(total_vram_bytes=8 * GiB,
                   adapter=FakeAdapter([{"name": "qwen3:8b",
                                         "size": 5_000_000_000,
                                         "size_vram": 2_500_000_000}]))
    result = arb.check_spill()
    assert result is not None
    log_event(db, actor="arbiter", kind="resource", action="cpu_spill",
              target="qwen3:8b",
              detail=f"cpu_share=0.5 downgrade num_ctx={result['num_ctx']}")
    assert count_events(db) == 1
    assert list_events(db)[0]["action"] == "cpu_spill"


# ---------------------------------------------------------------------------
# 10. Regression guards — X2 must not move existing behaviour
# ---------------------------------------------------------------------------

def test_num_ctx_default_still_8192_until_g5_probe():
    # L3/G5: the 12288 probe is OWED. X2 budgets at 12288, but the
    # Settings default must NOT silently change until the probe passes.
    assert _settings().num_ctx == 8192


def test_existing_num_ctx_for_tiers_unchanged():
    s = _settings()
    assert s.num_ctx_for("qwen3:8b") == 8192
    assert s.num_ctx_for("qwen3:1.7b") == 32768
    assert s.num_ctx_for("qwen3:14b") == 4096
