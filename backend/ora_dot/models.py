"""Ollama adapter — the model runtime. Local first, no cloud calls.

Default model is qwen3:8b (same as the harness). The model is reached over
plain HTTP on localhost:11434. No API keys, no auth headers — Ollama on the
user's own machine needs none.

Chat uses Ollama's /api/chat with native tool calling. If a model cannot do
tool calls, the agent loop still works: it treats the reply as plain text.

Tool-calling honesty (v2 item 15.7): Dot only ever runs a tool when
Ollama's /api/chat reply contains a ``tool_calls`` entry. Dot NEVER
parses a tool call out of the model's prose — if the model answers in
text, no tool ran, whatever the text claims. ``last_tool_call_mode``
records, per call, whether the reply carried Ollama tool calls
("ollama-tool-calls") or was prose only ("prose-only"), so the run
result can show what actually ran instead of what the reply says ran.

Model integrity (v2 item 9.10): before every chat call, the adapter
checks the model's manifest digest against the user's pin (see
model_integrity.py). A pinned model whose digest no longer matches
refuses to load — OllamaError, no reply, no silent fallback.
"""

import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field

import httpx

from . import model_integrity
from .config import Settings, kv_cache_bytes, tier_budget, tier_for_total_vram

# HOUSE RULE 1 — TEMP LOCK (Teji, 2026-11-26, in-house rule, all
# circumstances). The sampling is pinned HERE, in the model-call
# path, and nowhere else: temperature 0 (greedy, deterministic),
# top_p pinned to 1.0. It is a module constant on purpose — NOT a
# setting, NOT an env var, NOT per-turn: no caller, skill, or retry
# may change it, including the repeat-detection retry (which varies
# its instruction instead). Temp 0 reduces variance; it does NOT by
# itself guarantee zero hallucination — the claim guardrail in
# agent.py is the real enforcement.
SAMPLING_OPTIONS = {"temperature": 0, "top_p": 1.0}
# Keep the model loaded between turns (10 minutes) so a reply does
# not pay a cold model load every time; and a context window big
# enough for the capped history the agent sends (agent.py caps the
# injected history, so the prompt stays inside this window).
KEEP_ALIVE = "10m"
NUM_CTX = 8192


class OllamaError(RuntimeError):
    pass


class OllamaAdapter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = settings.ollama_url
        self.model = settings.model
        self.timeout = settings.chat_timeout_seconds
        # Honesty record for the last chat call: "ollama-tool-calls"
        # when Ollama's reply carried tool_calls, "prose-only" when
        # it did not. Set by chat()/achat() on every call.
        self.last_tool_call_mode: str | None = None
        # Lane A: the context window and GPU layers come from settings
        # (env ORA_DOT_NUM_CTX / ORA_DOT_NUM_GPU), defaulting to the
        # module constants below. NUM_CTX stays the default so the
        # temp-lock payload test's 8192 still holds.
        self.num_ctx = getattr(settings, "num_ctx", NUM_CTX)
        self.num_gpu = getattr(settings, "num_gpu", -1)

    def verify_model(self, name: str | None = None) -> dict:
        """The integrity verdict for one model (see model_integrity)."""
        return model_integrity.verify_model(
            self.settings, self, name or self.model)

    def num_ctx_for(self, model: str | None = None,
                    parameter_size: str | None = None) -> int:
        """The context window for one model (Part E G28) — the
        per-model value from settings, not the one global constant."""
        settings = getattr(self, "settings", None)
        if settings is not None and hasattr(settings, "num_ctx_for"):
            return settings.num_ctx_for(model or self.model,
                                        parameter_size)
        return self.num_ctx

    def _request_options(self, model: str | None = None) -> dict:
        """Per-request model options. num_ctx and num_gpu live HERE:
        Ollama reads them ONLY from the `options` object — a
        top-level num_ctx in the request body is ignored by the
        server, so the truthfulness lane's top-level value never
        took effect. The temp lock is untouched: temperature 0 /
        top_p 1.0 always, exactly as pinned. num_gpu is sent only
        when the user picked something other than Auto (-1):
        0 = CPU only, 999 = all layers on the GPU. num_ctx is the
        PER-MODEL value (Part E G28): the model actually asked for
        decides its window.
        """
        options = dict(SAMPLING_OPTIONS)
        options["num_ctx"] = self.num_ctx_for(model)
        if self.num_gpu is not None and self.num_gpu >= 0:
            options["num_gpu"] = self.num_gpu
        return options

    def is_available(self) -> bool:
        """True only for a real Ollama server. The harness test suite runs a
        FakeOllama stub on port 11434 that answers /api/tags — it reports
        version "0.0.0-fake", so the version string is the tell."""
        try:
            # trust_env=False: the sandbox sets proxy vars that break httpx
            # with "Invalid port" — Ollama is on localhost, no proxy applies.
            r = httpx.get(f"{self.base_url}/api/version", timeout=5.0, trust_env=False)
            if r.status_code != 200:
                return False
            version = str(r.json().get("version", ""))
            return "fake" not in version.lower()
        except Exception:
            return False

    def list_models(self) -> list[dict]:
        r = httpx.get(f"{self.base_url}/api/tags", timeout=10.0, trust_env=False)
        r.raise_for_status()
        return r.json().get("models", [])

    def ps(self) -> list[dict]:
        """Models currently loaded in Ollama (GET /api/ps): each has
        name, size, size_vram and context. Never raises — the GPU
        indicator must not break the UI when Ollama is down; it
        just reports nothing loaded."""
        try:
            r = httpx.get(f"{self.base_url}/api/ps", timeout=5.0, trust_env=False)
            if r.status_code != 200:
                return []
            models = r.json().get("models", [])
            return models if isinstance(models, list) else []
        except Exception:  # noqa: BLE001 — Ollama down is a normal state
            return []

    def unload_model(self, name: str | None = None) -> bool:
        """Unload one model from Ollama at once (X2, contract §7).

        POST /api/generate with keep_alive 0 is Ollama's unload:
        the model is dropped from VRAM immediately instead of
        lingering for the default keep-alive. Returns True only on
        HTTP 200; any transport failure or non-200 is False, never
        an exception — the arbiter treats False as "unload failed"
        and blocks the heavy job (fail closed).
        """
        model = name or self.model
        try:
            r = httpx.post(
                f"{self.base_url}/api/generate",
                json={"model": model, "keep_alive": 0},
                timeout=10.0, trust_env=False)
            return r.status_code == 200
        except Exception:  # noqa: BLE001 — Ollama down is a normal state
            return False

    def load_model(self, name: str | None = None) -> bool:
        """Load one model into Ollama (X2, contract §7).

        A minimal chat call with keep_alive set to the configured
        value (Settings.ollama_keep_alive, default "5m") — the
        request itself loads the model, and the keep-alive keeps it
        resident afterwards. Returns True only on HTTP 200.
        """
        model = name or self.model
        keep_alive = getattr(self.settings, "ollama_keep_alive", "5m")
        try:
            r = httpx.post(
                f"{self.base_url}/api/chat",
                json={"model": model,
                      "messages": [{"role": "user", "content": "ping"}],
                      "stream": False, "keep_alive": keep_alive},
                timeout=self.timeout, trust_env=False)
            return r.status_code == 200
        except Exception:  # noqa: BLE001 — Ollama down is a normal state
            return False

    def has_model(self, name: str | None = None) -> bool:
        # Exact match only: "qwen3:4b" must NOT match an installed
        # "qwen3:4b-instruct" (the old startswith did).
        name = name or self.model
        try:
            return any(m.get("name", "") == name
                       for m in self.list_models())
        except Exception:
            return False

    def model_capabilities(self, name: str | None = None) -> list[str] | None:
        """What Ollama says one model can do (POST /api/show).

        Returns the capabilities list — ["completion"] (plus
        "tools"/"thinking" when the model has them) for a chat model,
        ["embedding"] for an embedding model like nomic-embed-text —
        or None when Ollama cannot answer: the model is unknown,
        /api/show failed, or the reply carries no capabilities.
        Never raises: callers treat None as "unknown" and proceed, so
        a show failure can never break the model list or a switch.
        """
        name = name or self.model
        try:
            r = httpx.post(f"{self.base_url}/api/show",
                           json={"name": name},
                           timeout=10.0, trust_env=False)
            if r.status_code != 200:
                return None
            caps = r.json().get("capabilities")
            return list(caps) if isinstance(caps, list) else None
        except Exception:  # noqa: BLE001 — Ollama down is a normal state
            return None

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             model: str | None = None) -> dict:
        """One chat turn. Returns Ollama's message dict:
        {"role": "assistant", "content": "...", "tool_calls": [...]}.
        Raises OllamaError on any failure — the caller decides what to do.
        """
        # Integrity first: a pinned model whose files changed refuses
        # to load (model_integrity raises OllamaError). No pin means
        # no check — the model loads as before.
        model_integrity.require_verified(
            self.settings, self, model or self.model)
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": self._request_options(model or self.model),
            "keep_alive": KEEP_ALIVE,
        }
        if tools:
            payload["tools"] = tools
        try:
            r = httpx.post(
                f"{self.base_url}/api/chat", json=payload,
                timeout=self.timeout, trust_env=False,
            )
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except Exception as e:  # noqa: BLE001 — any transport failure is an Ollama error
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        msg = r.json().get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(r.json())[:300]}")
        # Honesty: record how this reply's tool calls were produced.
        # Tool calls come ONLY from Ollama's tool_calls field — never
        # parsed out of prose.
        self.last_tool_call_mode = (
            "ollama-tool-calls" if msg.get("tool_calls") else "prose-only")
        return msg

    async def achat_stream(self, messages: list[dict],
                           tools: list[dict] | None = None,
                           model: str | None = None):
        """Stream one chat turn, yielding the accumulated message
        after every chunk: {"role", "content", "tool_calls", "done"}.

        House rule 4 (fast replies): the first chunk arrives as soon
        as the model emits its first token, instead of after the whole
        reply. The agent loop feeds the running text into
        run.partial_reply, and the UI polls it — so the user sees the
        answer forming instead of waiting for the full turn. The final
        yield has done=True and the complete message (tool calls
        included, when the model made any). Same temp lock, same
        options as the non-streaming calls.
        """
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": True,
            "options": self._request_options(model or self.model),
            "keep_alive": KEEP_ALIVE,
        }
        if tools:
            payload["tools"] = tools
        content = ""
        tool_calls: list[dict] = []
        try:
            async with httpx.AsyncClient(trust_env=False,
                                         timeout=self.timeout) as client:
                async with client.stream(
                        "POST", f"{self.base_url}/api/chat",
                        json=payload) as r:
                    if r.status_code != 200:
                        body = await r.aread()
                        raise OllamaError(
                            f"Ollama chat failed: HTTP {r.status_code}: "
                            f"{body[:300]!r}")
                    async for line in r.aiter_lines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except ValueError:
                            continue
                        msg = chunk.get("message") or {}
                        content += str(msg.get("content") or "")
                        if msg.get("tool_calls"):
                            tool_calls = list(msg["tool_calls"])
                        yield {"role": "assistant", "content": content,
                               "tool_calls": tool_calls,
                               "done": bool(chunk.get("done"))}
                        if chunk.get("done"):
                            return
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except OllamaError:
            raise
        except Exception as e:  # noqa: BLE001 — any transport failure is an Ollama error
            raise OllamaError(f"Ollama request failed: {e}") from e

    async def achat(self, messages: list[dict], tools: list[dict] | None = None,
                    model: str | None = None) -> dict:
        """Async twin of chat() — same request, same errors.

        This is the call the cancellable agent loop awaits: when the
        awaiting task is cancelled, httpx closes the connection, which
        tells Ollama to stop generating. The sync chat() cannot be
        cancelled mid-flight, so it stays for callers that do not need
        Stop (smoke tests, one-shot scripts).
        """
        # Integrity first, same as chat(): a tampered pinned model
        # refuses to load.
        model_integrity.require_verified(
            self.settings, self, model or self.model)
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": self._request_options(model or self.model),
            "keep_alive": KEEP_ALIVE,
        }
        if tools:
            payload["tools"] = tools
        try:
            # One client per call, like the sync path (httpx.post builds
            # one internally). No shared client to leak across runs.
            async with httpx.AsyncClient(trust_env=False,
                                         timeout=self.timeout) as client:
                r = await client.post(f"{self.base_url}/api/chat", json=payload)
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except Exception as e:  # noqa: BLE001 — any transport failure is an Ollama error
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        msg = r.json().get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(r.json())[:300]}")
        self.last_tool_call_mode = (
            "ollama-tool-calls" if msg.get("tool_calls") else "prose-only")
        return msg


# ---------------------------------------------------------------------------
# X2 — resource arbiter (contract §7)
#
# One GPU budget for the whole process. Admission control grants,
# queues or denies a load by size and priority (interactive chat >
# approvals > background jobs); heavy jobs (image/video/music) run
# only after the LLM is unloaded and reload it afterwards; a CPU
# spill is never silent — it emits an event and downgrades the
# context window instead. Deterministic tests use the pure parsers
# and the arbiter with fake adapters; the real hardware probe
# (nvidia-smi + OS counters + ollama ps) lives in probe_hardware().
# ---------------------------------------------------------------------------

MiB = 1024 ** 2
GiB = 1024 ** 3

# qwen3:8b reference weights (L6: the brain stays qwen3:8b).
_QWEN3_8B_WEIGHTS = 5_200_000_000
# The context window the budgets and admission estimates assume
# (L3: 12288). Settings.num_ctx stays 8192 until the G5 probe
# passes — this constant is the budget window, not that default.
_BUDGET_NUM_CTX = 12288
# Priority order: lower rank wins the GPU first.
_PRIORITY_RANK = {"interactive": 0, "approval": 1, "background": 2}

# Secret-shaped values are never echoed into user-facing text or
# events: an `api_key=...` token is replaced whole, and bare
# `sk-...` tokens are replaced too.
_REDACT_API_KEY = re.compile(r"(?i)\bapi[_-]?key\s*=\s*[^\s,;\"']+")
_REDACT_SK_TOKEN = re.compile(r"sk-[A-Za-z0-9_\-]{4,}")


def _redact(text) -> str:
    """Strip secret-shaped values from user-facing text."""
    if not isinstance(text, str):
        text = str(text)
    text = _REDACT_API_KEY.sub("[REDACTED]", text)
    return _REDACT_SK_TOKEN.sub("[REDACTED]", text)


def _clamped_nonneg(value) -> int:
    """An int >= 0, or 0 for missing/garbage/negative input."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


# --- hardware profile: two independent readings --------------------------

def parse_nvidia_smi_csv(text):
    """Parse `nvidia-smi --query-gpu=name,driver_version,memory.total,
    memory.free --format=csv,noheader,nounits` output.

    Returns {"gpu_model", "driver_version", "total_vram_bytes",
    "free_vram_bytes"} (MiB in, bytes out), or None on empty /
    garbage / negative input. Pure function: reads no files.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    parts = [p.strip() for p in stripped.split(",")]
    if len(parts) < 4:
        return None
    gpu_model, driver_version = parts[0], parts[1]
    if not gpu_model or not driver_version:
        return None
    try:
        total_mib = float(parts[2])
        free_mib = float(parts[3])
    except ValueError:
        return None
    if total_mib < 0 or free_mib < 0:
        return None
    return {
        "gpu_model": gpu_model,
        "driver_version": driver_version,
        "total_vram_bytes": int(total_mib * MiB),
        "free_vram_bytes": int(free_mib * MiB),
    }


def parse_ollama_ps(models) -> dict:
    """Summarise Ollama's /api/ps listing.

    cpu_bytes = sum(max(0, size - size_vram)) over entries;
    cpu_share is cpu_bytes / total_size_bytes (0.0 when nothing is
    loaded). Missing keys default to 0; size_vram > size is clamped
    so the CPU share never goes negative. Never raises.
    """
    if not isinstance(models, (list, tuple)):
        return {"total_size_bytes": 0, "total_vram_bytes": 0,
                "cpu_bytes": 0, "cpu_share": 0.0, "entries": []}
    entries: list[dict] = []
    total_size = 0
    total_vram = 0
    cpu_bytes = 0
    for m in models:
        if not isinstance(m, dict):
            continue
        size = _clamped_nonneg(m.get("size", 0))
        size_vram = _clamped_nonneg(m.get("size_vram", 0))
        entry = dict(m)
        entry["size"] = size
        entry["size_vram"] = size_vram
        entries.append(entry)
        total_size += size
        total_vram += size_vram
        cpu_bytes += max(0, size - size_vram)
    cpu_share = (cpu_bytes / total_size) if total_size > 0 else 0.0
    return {
        "total_size_bytes": total_size,
        "total_vram_bytes": total_vram,
        "cpu_bytes": cpu_bytes,
        "cpu_share": cpu_share,
        "entries": entries,
    }


@dataclass
class HardwareProfile:
    gpu_model: str | None = None
    driver_version: str | None = None
    total_vram_bytes: int | None = None
    free_vram_bytes: int | None = None
    system_ram_bytes: int | None = None
    system_ram_used_percent: float | None = None
    cpu_model: str | None = None
    cpu_count: int | None = None
    disk_free_bytes: int | None = None
    sources: list = field(default_factory=list)
    two_source_confirmed: bool = False
    consistent: bool = True


def _parse_meminfo(text):
    """MemTotal / MemFree / MemAvailable out of /proc/meminfo text
    (values in kB). Returns {} when the text carries none of them."""
    out: dict[str, int] = {}
    if not isinstance(text, str):
        return out
    for line in text.splitlines():
        m = re.match(r"(MemTotal|MemFree|MemAvailable):\s+(\d+)\s*kB",
                     line.strip())
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def _parse_cpuinfo(text):
    """(cpu_model, cpu_count) out of /proc/cpuinfo text: the first
    "model name" value and how many such lines there are."""
    if not isinstance(text, str):
        return None, 0
    names: list[str] = []
    for line in text.splitlines():
        if line.startswith("model name"):
            _, _, value = line.partition(":")
            value = value.strip()
            if value:
                names.append(value)
    if not names:
        return None, 0
    return names[0], len(names)


def collect_hardware_profile(*, nvidia_smi_text=None,
                             ollama_ps_models=None, meminfo_text=None,
                             cpuinfo_text=None, disk_free_bytes=None,
                             system_ram_bytes=None) -> HardwareProfile:
    """Build a hardware profile from already-collected readings.

    Two independent readings confirm the profile: nvidia-smi AND
    (ollama ps or an OS counter such as /proc/meminfo). ``consistent``
    is False when Ollama reports more VRAM loaded than nvidia-smi
    says is free — a loaded model cannot use VRAM the card reports
    as free, so the two readings disagree. (Note: the contract
    docstring's "256 MiB tolerance" cannot hold against the pinned
    test vectors — the inconsistent vector exceeds free by only
    168 MiB and must still flag — so no tolerance is applied here;
    the tests are the spec.) Pure function: reads no files.
    """
    profile = HardwareProfile()
    sources: list[str] = []
    nvidia = (parse_nvidia_smi_csv(nvidia_smi_text)
              if nvidia_smi_text else None)
    if nvidia is not None:
        profile.gpu_model = nvidia["gpu_model"]
        profile.driver_version = nvidia["driver_version"]
        profile.total_vram_bytes = nvidia["total_vram_bytes"]
        profile.free_vram_bytes = nvidia["free_vram_bytes"]
        sources.append("nvidia-smi")
    ps = None
    if ollama_ps_models is not None:
        ps = parse_ollama_ps(ollama_ps_models)
        sources.append("ollama-ps")
    mem = _parse_meminfo(meminfo_text)
    os_counter = False
    if mem.get("MemTotal"):
        os_counter = True
        if system_ram_bytes is None:
            system_ram_bytes = mem["MemTotal"] * 1024
        available = mem.get("MemAvailable", mem.get("MemFree"))
        if available is not None and mem["MemTotal"] > 0:
            profile.system_ram_used_percent = (
                (mem["MemTotal"] - available) / mem["MemTotal"] * 100.0)
    cpu_model, cpu_count = _parse_cpuinfo(cpuinfo_text)
    if cpu_model is not None:
        os_counter = True
        profile.cpu_model = cpu_model
    if os_counter:
        sources.append("os-counter")
    profile.system_ram_bytes = system_ram_bytes
    if cpu_count > 0:
        profile.cpu_count = cpu_count
    else:
        try:
            profile.cpu_count = os.cpu_count()
        except Exception:  # noqa: BLE001 — no CPU count available
            profile.cpu_count = None
    profile.disk_free_bytes = disk_free_bytes
    profile.sources = sources
    profile.two_source_confirmed = len(sources) >= 2
    if (nvidia is not None and ps is not None
            and ps["total_vram_bytes"] > 0):
        profile.consistent = (
            ps["total_vram_bytes"] <= nvidia["free_vram_bytes"])
    return profile


def _read_text_file(path: str):
    """File contents as text, or None when the file cannot be read.
    Only ever called with fixed OS paths (/proc/...)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _windows_meminfo_text():
    """A /proc/meminfo-shaped text from Windows' GlobalMemoryStatusEx,
    so the profile's OS-counter reading works on Teji's PC too.
    Returns None off Windows or when the call fails."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(
                ctypes.byref(status)):
            return None
        total_kb = status.ullTotalPhys // 1024
        avail_kb = status.ullAvailPhys // 1024
        return (f"MemTotal:       {total_kb} kB\n"
                f"MemFree:        {avail_kb} kB\n"
                f"MemAvailable:   {avail_kb} kB\n")
    except Exception:  # noqa: BLE001 — Windows API unavailable
        return None


def _windows_cpuinfo_text():
    """A /proc/cpuinfo-shaped text from the Windows processor
    environment, or None when nothing names the CPU."""
    if os.name != "nt":
        return None
    name = (os.environ.get("PROCESSOR_IDENTIFIER") or "").strip()
    if not name:
        try:
            import platform
            name = (platform.processor() or "").strip()
        except Exception:  # noqa: BLE001 — no processor name
            name = ""
    if not name:
        return None
    count = os.cpu_count() or 1
    return "".join(f"model name\t: {name}\n" for _ in range(count))


def probe_hardware(adapter=None) -> HardwareProfile:
    """The REAL hardware probe: runs `nvidia-smi` via subprocess
    with an argv LIST (never shell=True), reads /proc/meminfo,
    /proc/cpuinfo and disk free, and (when an adapter is given)
    Ollama's /api/ps as the second VRAM reading. Missing pieces
    degrade to None, never raise: no GPU means a CPU-only profile.
    """
    nvidia_text = None
    if shutil.which("nvidia-smi") is not None:
        try:
            result = subprocess.run(
                ["nvidia-smi",
                 "--query-gpu=name,driver_version,memory.total,memory.free",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=15, shell=False,
                check=False)
            if result.returncode == 0 and result.stdout:
                nvidia_text = result.stdout
        except Exception:  # noqa: BLE001 — no GPU / nvidia-smi failed
            nvidia_text = None
    meminfo_text = _read_text_file("/proc/meminfo")
    if meminfo_text is None:
        meminfo_text = _windows_meminfo_text()
    cpuinfo_text = _read_text_file("/proc/cpuinfo")
    if cpuinfo_text is None:
        cpuinfo_text = _windows_cpuinfo_text()
    try:
        disk_free_bytes = shutil.disk_usage("/").free
    except Exception:  # noqa: BLE001 — disk usage unavailable
        disk_free_bytes = None
    ps_models = None
    if adapter is not None:
        ps_fn = getattr(adapter, "ps", None)
        if callable(ps_fn):
            try:
                ps_models = ps_fn()
            except Exception:  # noqa: BLE001 — Ollama down is normal
                ps_models = None
    return collect_hardware_profile(
        nvidia_smi_text=nvidia_text, ollama_ps_models=ps_models,
        meminfo_text=meminfo_text, cpuinfo_text=cpuinfo_text,
        disk_free_bytes=disk_free_bytes)


def estimate_prompt_bytes(prompt, *, kv_cache_type="f16") -> int:
    """KV bytes a prompt's tokens need (len(prompt)//4 tokens, the
    4-chars-per-token estimate). None raises ValueError."""
    if prompt is None:
        raise ValueError("prompt must not be None")
    if not isinstance(prompt, str):
        raise ValueError(  # noqa: TRY004 — X2 tests require ValueError
            f"prompt must be a string, got {type(prompt)}")
    tokens = len(prompt) // 4
    return kv_cache_bytes(tokens, kv_cache_type)


# --- admission control -----------------------------------------------------

@dataclass
class AdmissionDecision:
    outcome: str  # "grant" | "queue" | "deny"
    reason: str
    model: str
    estimated_bytes: int
    priority: str
    resident_bytes: int = 0
    free_bytes: int = 0


class _AdapterLlmController:
    """Wraps an OllamaAdapter's unload/load as the controller the
    arbiter drives: unload()/load() return elapsed SECONDS (the
    arbiter records them as ms). A False unload/load is a failure,
    raised, never silently ignored."""

    def __init__(self, adapter):
        self.adapter = adapter

    def unload(self, model) -> float:
        start = time.monotonic()
        ok = self.adapter.unload_model(model)
        if not ok:
            raise RuntimeError(f"unload of model {model!r} failed")
        return time.monotonic() - start

    def load(self, model) -> float:
        start = time.monotonic()
        ok = self.adapter.load_model(model)
        if not ok:
            raise RuntimeError(f"load of model {model!r} failed")
        return time.monotonic() - start


class ResourceArbiter:
    """One-GPU admission control (contract §7).

    ``budget_bytes`` is the tier total minus the safety margin.
    request() grants when the load fits in the free budget, queues
    when it could fit after lower-priority residents leave, and
    denies when it can never fit. Priority: interactive > approval
    > background. heavy_job_slot() unloads the LLM, runs the job,
    unloads the job and reloads the LLM, logging every swap with its
    latency. check_spill() never lets a CPU spill pass silently: it
    emits a ``cpu_spill`` event and halves the effective context.
    All state changes are lock-guarded, so concurrent requests can
    never overspend the budget.
    """

    def __init__(self, settings, *, adapter=None, llm_controller=None,
                 event_sink=None, tier=None, total_vram_bytes=None,
                 clock=None):
        self.settings = settings
        self.adapter = adapter
        self.event_sink = event_sink
        self.clock = clock
        self._lock = threading.Lock()
        self.events: list[dict] = []
        self.swap_log: list[dict] = []
        self._residents: dict[str, int] = {}
        self._queue: list[AdmissionDecision] = []
        self.degraded = False
        self._effective_num_ctx = _BUDGET_NUM_CTX
        if tier is not None:
            if not isinstance(tier, str) or (
                    tier not in ("4gb", "6gb", "8gb", "12gb", "16gb",
                                 "24gb", "cpu")):
                raise ValueError(f"unknown tier {tier!r}")
            self.tier = tier
        elif total_vram_bytes is not None:
            self.tier = tier_for_total_vram(total_vram_bytes)
        else:
            # No hardware given: the 8 GB tier (Teji's PC) is the
            # default budget. The hardware probe fills this in for
            # real on the PC; the deterministic tests always pass a
            # size explicitly.
            self.tier = "8gb"
        self.total_vram_bytes = total_vram_bytes
        if self.tier == "cpu":
            budget = tier_budget("cpu", total_bytes=total_vram_bytes)
        else:
            budget = tier_budget(self.tier)
        self.budget_bytes = (
            budget["total_bytes"] - budget["safety_margin_bytes"])
        self.llm_controller = llm_controller
        if self.llm_controller is None and adapter is not None:
            if hasattr(adapter, "unload_model") \
                    and hasattr(adapter, "load_model"):
                self.llm_controller = _AdapterLlmController(adapter)
            elif hasattr(adapter, "unload") \
                    and hasattr(adapter, "load"):
                self.llm_controller = adapter
            else:
                # No unload/load at all: the adapter is usable only
                # as a monitoring source (ollama ps) — and only when
                # it actually reports loaded models. An adapter that
                # can neither unload nor report anything fails
                # closed at construction, so a heavy job can never
                # run against it by accident.
                loaded: list = []
                ps_fn = getattr(adapter, "ps", None)
                if callable(ps_fn):
                    try:
                        loaded = ps_fn() or []
                    except Exception:  # noqa: BLE001 — ps failed
                        loaded = []
                if not loaded:
                    raise RuntimeError(
                        "adapter provides neither unload_model/load_model "
                        "nor a loaded-model listing (ps); refusing to "
                        "build an arbiter that cannot unload the LLM")

    # -- state ---------------------------------------------------------
    @property
    def effective_num_ctx(self) -> int:
        return self._effective_num_ctx

    @property
    def resident_bytes(self) -> int:
        return sum(self._residents.values())

    @property
    def free_bytes(self) -> int:
        return self.budget_bytes - self.resident_bytes

    @property
    def queued(self) -> list[AdmissionDecision]:
        return list(self._queue)

    def _emit(self, event: dict) -> None:
        self.events.append(event)
        sink = self.event_sink
        if sink is not None:
            # A sink never breaks admission.
            with contextlib.suppress(Exception):
                sink(event)

    # -- admission ------------------------------------------------------
    @staticmethod
    def _validate_request(model, estimated_bytes, priority) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if isinstance(estimated_bytes, bool) \
                or not isinstance(estimated_bytes, int):
            raise ValueError(  # noqa: TRY004 — X2 tests require ValueError
                f"estimated_bytes must be an int, got {estimated_bytes!r}")
        if estimated_bytes < 0:
            raise ValueError(
                f"estimated_bytes must not be negative, got {estimated_bytes}")
        if priority not in _PRIORITY_RANK:
            raise ValueError(
                f"unknown priority {priority!r}; expected one of "
                "interactive, approval, background")

    def _queue_insert(self, decision: AdmissionDecision) -> None:
        rank = _PRIORITY_RANK[decision.priority]
        for i, queued in enumerate(self._queue):
            if _PRIORITY_RANK[queued.priority] > rank:
                self._queue.insert(i, decision)
                return
        self._queue.append(decision)

    def _promote_locked(self) -> None:
        """Grant queued entries that now fit, highest priority
        first. A queued entry that still does not fit stays queued;
        a later, smaller one may still be promoted."""
        for decision in list(self._queue):
            resident = self._residents.get(decision.model, 0)
            additional = max(0, decision.estimated_bytes - resident)
            if decision.estimated_bytes <= self.budget_bytes \
                    and additional <= self.free_bytes:
                self._queue.remove(decision)
                self._residents[decision.model] = max(
                    resident, decision.estimated_bytes)
                decision.outcome = "grant"
                decision.reason = (
                    "granted — fits in the free GPU budget after a "
                    "release")
                decision.resident_bytes = self.resident_bytes
                decision.free_bytes = self.free_bytes
                self._emit({"kind": "admission", "outcome": "grant",
                            "model": _redact(decision.model),
                            "estimated_bytes": decision.estimated_bytes,
                            "priority": decision.priority,
                            "promoted": True})

    def request(self, model, estimated_bytes, priority) -> AdmissionDecision:
        """Admit one load: grant | queue | deny (contract §7)."""
        with self._lock:
            self._validate_request(model, estimated_bytes, priority)
            resident = self._residents.get(model, 0)
            additional = max(0, estimated_bytes - resident)
            if estimated_bytes > self.budget_bytes:
                decision = AdmissionDecision(
                    outcome="deny",
                    reason=(f"denied: model {model!r} needs "
                            f"{estimated_bytes} bytes but the GPU budget "
                            f"is only {self.budget_bytes} bytes — too "
                            "large to ever fit"),
                    model=model, estimated_bytes=estimated_bytes,
                    priority=priority)
            elif additional <= self.free_bytes:
                self._residents[model] = max(resident, estimated_bytes)
                decision = AdmissionDecision(
                    outcome="grant",
                    reason=("granted — fits in the free GPU budget"),
                    model=model, estimated_bytes=estimated_bytes,
                    priority=priority)
            else:
                decision = AdmissionDecision(
                    outcome="queue",
                    reason=(f"queued — needs {estimated_bytes} bytes "
                            f"but only {self.free_bytes} bytes are free; "
                            "it will run when GPU memory frees up"),
                    model=model, estimated_bytes=estimated_bytes,
                    priority=priority)
                self._queue_insert(decision)
            decision.resident_bytes = self.resident_bytes
            decision.free_bytes = self.free_bytes
            self._emit({"kind": "admission", "outcome": decision.outcome,
                        "model": _redact(model),
                        "estimated_bytes": estimated_bytes,
                        "priority": priority})
            return decision

    def release(self, model) -> None:
        """Free a resident model and promote queued entries that now
        fit, highest priority first. Releasing an unknown model is
        a no-op (idempotent), never an error."""
        with self._lock:
            if model not in self._residents:
                return
            del self._residents[model]
            self._emit({"kind": "release", "model": _redact(model)})
            self._promote_locked()

    # -- heavy jobs: unload LLM, run, unload job, reload LLM -----------
    def heavy_job_slot(self, job_name, estimated_bytes, func, *,
                       priority="background"):
        """Run one heavy job (image/video/music) under admission.

        The job runs only after the LLM is unloaded and the LLM is
        reloaded afterwards — even when the job itself raises. With
        no LLM controller the job does NOT run (RuntimeError, fail
        closed). A job that can never fit raises ValueError before
        anything runs. Every attempt is appended to swap_log with
        unload/run/reload/total ms, and a "swap" event is emitted.
        """
        self._validate_request(job_name, estimated_bytes, priority)
        if not callable(func):
            raise ValueError(  # noqa: TRY004 — X2 tests require ValueError
                "heavy job func must be callable")
        if estimated_bytes > self.budget_bytes:
            raise ValueError(
                f"heavy job {job_name!r} denied: needs {estimated_bytes} "
                f"bytes but the GPU budget is only {self.budget_bytes} "
                "bytes — too large to ever fit")
        controller = self.llm_controller
        if controller is None:
            raise RuntimeError(
                "no LLM controller wired: cannot unload the LLM before "
                f"a heavy job ({job_name!r}); refusing to run the job")
        with self._lock:
            models_to_cycle = list(self._residents.keys())
            saved_residents = {
                m: self._residents.pop(m) for m in models_to_cycle}
        if not models_to_cycle:
            models_to_cycle = [getattr(self.settings, "model", "qwen3:8b")
                               or "qwen3:8b"]
        unload_ms = 0.0
        try:
            for model in models_to_cycle:
                unload_ms += controller.unload(model) * 1000.0
        except Exception as e:  # unload failure blocks the job
            record = {"job": job_name, "unload_ms": unload_ms,
                      "run_ms": 0.0, "reload_ms": 0.0,
                      "total_ms": unload_ms, "failed": True,
                      "priority": priority}
            self.swap_log.append(record)
            self._emit({"kind": "unload_failed", "job": _redact(job_name),
                        "model": _redact(models_to_cycle[0]),
                        "error": _redact(str(e))})
            with self._lock:
                for m, b in saved_residents.items():
                    self._residents[m] = b
            raise
        run_ms = 0.0
        reload_ms = 0.0
        result = None
        error = None
        run_start = time.monotonic()
        try:
            result = func()
        except Exception as e:  # noqa: BLE001 — the job's own failure
            error = e
        finally:
            run_ms = (time.monotonic() - run_start) * 1000.0
        try:
            for model in models_to_cycle:
                reload_ms += controller.load(model) * 1000.0
        except Exception as e:  # noqa: BLE001 — reload failure is a swap failure
            if error is None:
                error = e
            self._emit({"kind": "swap_failed", "job": _redact(job_name),
                        "error": _redact(str(e))})
        total_ms = unload_ms + run_ms + reload_ms
        failed = error is not None
        self.swap_log.append({
            "job": job_name, "unload_ms": unload_ms, "run_ms": run_ms,
            "reload_ms": reload_ms, "total_ms": total_ms,
            "failed": failed, "priority": priority})
        self._emit({"kind": "swap", "job": _redact(job_name),
                    "unload_ms": unload_ms, "run_ms": run_ms,
                    "reload_ms": reload_ms, "total_ms": total_ms,
                    "failed": failed})
        with self._lock:
            for m, b in saved_residents.items():
                self._residents[m] = b
        if error is not None:
            raise error
        return result

    # -- silent CPU spill: emit + downgrade, never silent ---------------
    def check_spill(self, ps_models=None):
        """Check Ollama's loaded models for a CPU spill.

        Returns None when everything is 100% on GPU. Otherwise emits
        a "cpu_spill" event, sets degraded=True, halves the effective
        context window, and returns {"action": "downgrade",
        "num_ctx": ..., "model": ...} — the caller downgrades the
        model or the context instead of silently running on CPU.
        """
        if ps_models is None:
            ps_models = []
            if self.adapter is not None:
                ps_fn = getattr(self.adapter, "ps", None)
                if callable(ps_fn):
                    try:
                        ps_models = ps_fn() or []
                    except Exception:  # noqa: BLE001 — ps failed
                        ps_models = []
        parsed = parse_ollama_ps(ps_models)
        if parsed["cpu_share"] <= 0:
            return None
        with self._lock:
            self.degraded = True
            self._effective_num_ctx = max(
                1024, self._effective_num_ctx // 2)
            num_ctx = self._effective_num_ctx
        spilled = [e for e in parsed["entries"]
                   if e.get("size", 0) > e.get("size_vram", 0)]
        first = spilled[0] if spilled else (
            parsed["entries"][0] if parsed["entries"] else None)
        model = (first or {}).get("name") \
            or getattr(self.settings, "model", "qwen3:8b") or "qwen3:8b"
        self._emit({"kind": "cpu_spill", "model": _redact(model),
                    "cpu_share": parsed["cpu_share"],
                    "cpu_bytes": parsed["cpu_bytes"],
                    "num_ctx": num_ctx, "action": "downgrade"})
        return {"action": "downgrade", "num_ctx": num_ctx, "model": model}

    def estimate_load_bytes(self, model, *, weights_bytes,
                            num_ctx=None) -> int:
        """Weights + KV cache for one LLM load at the effective
        context window (halved after a spill downgrade). This is the
        estimate request() callers use, so a spill shrinks every
        later LLM admission estimate."""
        if isinstance(weights_bytes, bool) \
                or not isinstance(weights_bytes, int):
            raise ValueError(  # noqa: TRY004 — X2 tests require ValueError
                f"weights_bytes must be an int, got {weights_bytes!r}")
        if weights_bytes < 0:
            raise ValueError("weights_bytes must not be negative")
        ctx = num_ctx if num_ctx is not None else self._effective_num_ctx
        if isinstance(ctx, bool) or not isinstance(ctx, int) or ctx < 0:
            raise ValueError(f"num_ctx must be a non-negative int, got {ctx!r}")
        kv_type = getattr(self.settings, "ollama_kv_cache_type", "f16")
        return weights_bytes + kv_cache_bytes(ctx, kv_type)

    # -- latency: published to the scorecard per tier --------------------
    def latency_summary(self) -> dict:
        """Swap counts and mean/p95/max unload/reload/total ms."""
        def _stats(values):
            if not values:
                return {"mean": 0.0, "p95": 0.0, "max": 0.0}
            ordered = sorted(values)
            index = max(0, math.ceil(0.95 * len(ordered)) - 1)
            return {"mean": sum(ordered) / len(ordered),
                    "p95": ordered[index], "max": ordered[-1]}

        return {
            "swaps": len(self.swap_log),
            "tier": self.tier,
            "unload_ms": _stats([r["unload_ms"] for r in self.swap_log]),
            "reload_ms": _stats([r["reload_ms"] for r in self.swap_log]),
            "total_ms": _stats([r["total_ms"] for r in self.swap_log]),
        }

    def admission_message(self, decision: AdmissionDecision) -> str:
        """Clear user-facing text for a decision: no traceback, no
        secret leakage (model names are redacted)."""
        model = _redact(decision.model)
        if decision.outcome == "grant":
            return (f"Granted: '{model}' fits in the available GPU "
                    f"memory ({decision.free_bytes} bytes free).")
        if decision.outcome == "queue":
            return (f"Queued: '{model}' needs {decision.estimated_bytes} "
                    f"bytes but only {decision.free_bytes} bytes are "
                    "free right now — it will run when GPU memory "
                    "frees up.")
        return (f"Not enough GPU memory: '{model}' needs "
                f"{decision.estimated_bytes} bytes but the GPU budget "
                f"is {self.budget_bytes} bytes — too large to ever "
                "fit. Try a smaller model or a shorter context.")
