"""Model Autopilot — first-run model setup for ORA dot.

What it does, in order:
1. Detect this machine (CPU, RAM, GPU, free disk) and the Ollama that is
   ALREADY installed. Autopilot only ever talks to Ollama over HTTP — it
   never starts, stops, restarts, overwrites, or reconfigures the user's
   Ollama. If Ollama is not running, Autopilot says so and stops.
2. Recommend ONE model that fits this machine, plus ONE lighter fallback.
   The candidate default is qwen3:8b, but the recommendation is earned by
   the checks, not assumed: if 8b does not fit, a smaller model wins.
3. Download the chosen model ONLY after the user consents, with the size
   and the free disk shown first, with progress and one retry.
4. Prove the downloaded model really works: a short reply, then a
   passage-based question answered from a test document the model is
   given in the prompt. A model that cannot answer from the passage
   does not pass verification.

Nothing here touches access.py, tools.py, documents.py, agent.py, or
the frontend. No cloud calls: everything is localhost + local files.
"""

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

import httpx

# ---------------------------------------------------------------------------
# Model catalogue — the only models Autopilot may recommend or download.
# Sizes are the on-disk size Ollama needs, in bytes (rounded up from the
# real blobs: qwen3:8b ~5.2 GB, qwen3:4b ~2.5 GB, qwen3:1.7b ~1.4 GB).
# min_ram_gb is total system RAM; min_vram_gb is GPU memory. A model fits
# when the disk fits AND (RAM fits OR GPU VRAM fits).
# ---------------------------------------------------------------------------
GB = 1024 ** 3

CANDIDATES = [
    {
        "name": "qwen3:8b",
        "size_bytes": 5_200_000_000,
        "min_ram_gb": 8,
        "min_vram_gb": 6,
        "context_window": 32768,
        "default_context": 4096,
        "note": "Default Dot model — best answers on this class of machine.",
    },
    {
        "name": "qwen3:4b",
        "size_bytes": 2_500_000_000,
        "min_ram_gb": 4,
        "min_vram_gb": 3,
        "context_window": 32768,
        "default_context": 4096,
        "note": "Lighter fallback — same family, smaller, faster on weak GPUs.",
    },
    {
        "name": "qwen3:1.7b",
        "size_bytes": 1_400_000_000,
        "min_ram_gb": 2,
        "min_vram_gb": 2,
        "context_window": 32768,
        "default_context": 4096,
        "note": "Lightest fallback — runs almost anywhere, weakest answers.",
    },
]

# Free disk must cover the model plus this much headroom.
DISK_HEADROOM_BYTES = 1 * GB

CATALOG = {c["name"]: c for c in CANDIDATES}


def _total_ram_bytes() -> int | None:
    """Total system RAM in bytes, or None when it cannot be measured."""
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().total)
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            class _Mem(ctypes.Structure):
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

            mem = _Mem()
            mem.dwLength = ctypes.sizeof(_Mem)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                return int(mem.ullTotalPhys)
        except Exception:
            pass
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
        m = re.search(r"MemTotal:\s+(\d+)\s+kB", text)
        if m:
            return int(m.group(1)) * 1024
    except Exception:
        pass
    return None


def _gpu_info() -> dict | None:
    """One GPU via nvidia-smi, or None (no NVIDIA GPU / tool missing).

    None means "unknown", not "no GPU" — an AMD/Intel GPU is not
    measured here and must not be reported as absent.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    line = out.stdout.strip().splitlines()[0]
    name, _, total = line.partition(",")
    try:
        vram_mib = int(total.strip())
    except ValueError:
        return {"name": name.strip(), "vram_bytes": None}
    return {"name": name.strip(), "vram_bytes": vram_mib * 1024 * 1024}


def detect_hardware() -> dict:
    """CPU / RAM / GPU of this machine. Read-only, no side effects."""
    ram = _total_ram_bytes()
    gpu = _gpu_info()
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "ram_bytes": ram,
        "ram_gb": round(ram / GB, 1) if ram else None,
        "gpu": gpu,
    }


def ollama_models_dir() -> Path:
    """Where Ollama keeps its models — the drive the download must fit on."""
    if v := os.environ.get("OLLAMA_MODELS"):
        return Path(v)
    return Path.home() / ".ollama" / "models"


def detect_disk(path: Path | None = None) -> dict:
    """Free disk on the drive holding Ollama's models (or `path`)."""
    target = Path(path) if path else ollama_models_dir()
    anchor = target if target.exists() else target.parent
    while not anchor.exists():
        anchor = anchor.parent
    usage = shutil.disk_usage(str(anchor))
    return {
        "path": str(target),
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "free_gb": round(usage.free / GB, 1),
    }


# ---------------------------------------------------------------------------
# Existing Ollama — detect only. Never start, stop, or reconfigure it.
# ---------------------------------------------------------------------------

def detect_ollama(base_url: str, get=None) -> dict:
    """Probe the Ollama that is already there.

    `get` is injectable for tests (defaults to httpx.get). Returns
    reachable / real (not a test stub) / version / installed model names.
    """
    get = get or (lambda url, **kw: httpx.get(url, timeout=5.0, trust_env=False))
    result: dict = {
        "url": base_url,
        "reachable": False,
        "real": False,
        "version": None,
        "models": [],
        "error": None,
    }
    try:
        r = get(f"{base_url.rstrip('/')}/api/version")
    except Exception as e:  # noqa: BLE001 — Ollama down is a normal state
        result["error"] = f"cannot reach Ollama at {base_url}: {e}"
        return result
    if r.status_code != 200:
        result["error"] = f"Ollama /api/version returned HTTP {r.status_code}"
        return result
    result["reachable"] = True
    version = str(r.json().get("version", ""))
    result["version"] = version or None
    result["real"] = "fake" not in version.lower()
    try:
        r = get(f"{base_url.rstrip('/')}/api/tags")
        if r.status_code == 200:
            result["models"] = [
                m.get("name", "") for m in r.json().get("models", [])
            ]
    except Exception:
        pass
    return result


def model_context_length(base_url: str, model: str) -> int | None:
    """Context length Ollama reports for an installed model, else None."""
    try:
        r = httpx.post(
            f"{base_url.rstrip('/')}/api/show", json={"name": model},
            timeout=10.0, trust_env=False,
        )
        if r.status_code != 200:
            return None
        info = r.json().get("model_info", {}) or {}
        for key in ("llama.context_length", "qwen3.context_length"):
            if key in info:
                return int(info[key])
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Recommendation — ONE model + ONE lighter fallback, earned by the checks.
# ---------------------------------------------------------------------------

def _fits(candidate: dict, hardware: dict, disk: dict) -> tuple[bool, str]:
    if disk["free_bytes"] < candidate["size_bytes"] + DISK_HEADROOM_BYTES:
        need = round((candidate["size_bytes"] + DISK_HEADROOM_BYTES) / GB, 1)
        return False, (
            f"needs {need} GB free disk, has {disk['free_gb']} GB"
        )
    ram_gb = hardware.get("ram_gb")
    gpu = hardware.get("gpu") or {}
    vram_gb = (
        round(gpu["vram_bytes"] / GB, 1)
        if gpu.get("vram_bytes") else None
    )
    if ram_gb is not None and ram_gb >= candidate["min_ram_gb"]:
        return True, f"RAM {ram_gb} GB >= {candidate['min_ram_gb']} GB"
    if vram_gb is not None and vram_gb >= candidate["min_vram_gb"]:
        return True, f"GPU VRAM {vram_gb} GB >= {candidate['min_vram_gb']} GB"
    if ram_gb is None and vram_gb is None:
        # Hardware could not be measured — do not block on a guess, but
        # say so plainly; the disk check above already passed.
        return True, "RAM/GPU could not be measured — disk fits, trying it"
    return False, (
        f"needs {candidate['min_ram_gb']} GB RAM or "
        f"{candidate['min_vram_gb']} GB VRAM, "
        f"has RAM {ram_gb} GB / VRAM {vram_gb} GB"
    )


def recommend(hardware: dict, disk: dict, installed: list[str]) -> dict:
    """Pick the biggest fitting candidate; the fallback is the next
    lighter one. A model that is already installed is still the
    recommendation — downloading it again is pointless."""
    picked = None
    picked_reason = ""
    for cand in CANDIDATES:
        ok, reason = _fits(cand, hardware, disk)
        if ok:
            picked = cand
            picked_reason = reason
            break
        picked_reason = reason
    if picked is None:
        return {
            "model": None,
            "fallback": None,
            "reason": f"no catalog model fits this machine: {picked_reason}",
            "already_installed": False,
        }
    idx = CANDIDATES.index(picked)
    fallback = CANDIDATES[idx + 1] if idx + 1 < len(CANDIDATES) else None
    return {
        "model": picked["name"],
        "size_bytes": picked["size_bytes"],
        "size_gb": round(picked["size_bytes"] / GB, 1),
        "context_window": picked["context_window"],
        "default_context": picked["default_context"],
        "reason": picked_reason,
        "note": picked["note"],
        "already_installed": any(
            name.startswith(picked["name"]) for name in installed
        ),
        "fallback": (
            {
                "model": fallback["name"],
                "size_bytes": fallback["size_bytes"],
                "size_gb": round(fallback["size_bytes"] / GB, 1),
                "context_window": fallback["context_window"],
                "note": fallback["note"],
            }
            if fallback else None
        ),
    }


def autopilot_status(base_url: str) -> dict:
    """The full first-run report: hardware + disk + Ollama + picks."""
    hardware = detect_hardware()
    disk = detect_disk()
    ollama = detect_ollama(base_url)
    rec = recommend(hardware, disk, ollama["models"])
    checks = [
        {
            "name": "ollama_running",
            "ok": ollama["reachable"] and ollama["real"],
            "detail": (
                f"Ollama {ollama['version']} at {base_url}"
                if ollama["reachable"]
                else (ollama["error"] or "Ollama is not running")
            ),
        },
        {
            "name": "disk_fits_recommendation",
            "ok": rec["model"] is not None,
            "detail": (
                f"{rec['model']} needs {rec['size_gb']} GB + 1 GB headroom; "
                f"{disk['free_gb']} GB free"
                if rec["model"]
                else rec["reason"]
            ),
        },
    ]
    if rec["model"]:
        ctx = model_context_length(base_url, rec["model"])
        checks.append({
            "name": "context_window",
            "ok": True,
            "detail": (
                f"{rec['model']} reports context length {ctx}"
                if ctx
                else (
                    f"{rec['model']} supports {rec['context_window']} tokens "
                    f"(Ollama default {rec['default_context']}); "
                    "live value unknown until the model is installed"
                )
            ),
        })
    return {
        "hardware": hardware,
        "disk": disk,
        "ollama": ollama,
        "recommendation": rec,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# Download — ONLY after the user's consent (enforced by the endpoint).
# Progress comes from Ollama's /api/pull stream; one retry on failure.
# ---------------------------------------------------------------------------

class PullError(RuntimeError):
    pass


def pull_model(base_url: str, name: str, on_progress=None,
               stream_fn=None, max_attempts: int = 2) -> dict:
    """Pull `name` from Ollama. Returns progress summary.

    `stream_fn` is injectable for tests; by default it streams
    POST {base_url}/api/pull. Retries ONCE on a transport failure.
    A retry never re-downloads finished layers — Ollama resumes them.
    """
    import time

    def _once():
        if stream_fn is not None:
            return stream_fn(name)
        ctx = httpx.stream(
            "POST", f"{base_url.rstrip('/')}/api/pull",
            json={"name": name, "stream": True},
            timeout=1800.0, trust_env=False,
        )
        return ctx

    last_error: Exception | None = None
    started = time.monotonic()
    for attempt in range(1, max_attempts + 1):
        completed = 0
        total = 0
        status = ""
        try:
            with _once() as r:
                if getattr(r, "status_code", 200) != 200:
                    raise PullError(
                        f"Ollama pull failed: HTTP {r.status_code}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    status = str(event.get("status", status))
                    total = int(event.get("total") or total)
                    completed = int(event.get("completed") or completed)
                    if on_progress is not None:
                        on_progress({
                            "status": status,
                            "completed": completed,
                            "total": total,
                        })
                    if status == "success":
                        break
            if status != "success":
                raise PullError(
                    f"pull ended without success (last status: {status!r})")
            return {
                "ok": True,
                "model": name,
                "status": status,
                "bytes_total": total,
                "bytes_completed": completed,
                "attempts": attempt,
                "seconds": round(time.monotonic() - started, 1),
            }
        except (PullError, httpx.TransportError, httpx.TimeoutException) as e:
            last_error = e
            if attempt == max_attempts:
                raise PullError(
                    f"pull of {name} failed after {max_attempts} attempts: {e}"
                ) from e
    raise PullError(str(last_error))  # pragma: no cover - loop always raises


# ---------------------------------------------------------------------------
# Verification — a REAL generation check, not "the download finished".
# ---------------------------------------------------------------------------

TEST_PASSAGE = (
    "Alder Grove proposal: price $12,300, timeline 3 weeks. "
    "Includes 2 training sessions and email support for 60 days. "
    "Excludes data migration."
)
TEST_QUESTION = (
    "Using ONLY the passage above, what is the price in the "
    "Alder Grove proposal? Reply with the price only."
)
TEST_EXPECTED = "12,300"


def verify_model(chat_fn, model: str) -> dict:
    """Two real checks against a downloaded model.

    `chat_fn(messages, model=...)` returns Ollama's message dict.
    1. Short reply — the model can generate at all.
    2. Passage-based — the answer must come from the test passage
       given in the prompt (price $12,300), not from memory.
    """
    checks = []
    try:
        msg = chat_fn(
            [{"role": "user",
              "content": "Reply with exactly the word OK and nothing else."}],
            model=model,
        )
        reply = str((msg or {}).get("content", ""))
    except Exception as e:  # noqa: BLE001 — a failed check is a failed check
        reply = ""
        checks.append({"name": "short_reply", "passed": False,
                       "reply": "", "error": str(e)[:200]})
        return {"ok": False, "model": model, "checks": checks}
    checks.append({
        "name": "short_reply",
        "passed": bool(reply.strip()) and "OK" in reply.upper(),
        "reply": reply.strip()[:200],
    })
    try:
        msg = chat_fn(
            [{"role": "user",
              "content": f"Passage: {TEST_PASSAGE}\n\n{TEST_QUESTION}"}],
            model=model,
        )
        reply2 = str((msg or {}).get("content", ""))
    except Exception as e:  # noqa: BLE001
        checks.append({"name": "passage_question", "passed": False,
                       "reply": "", "error": str(e)[:200]})
        return {"ok": False, "model": model, "checks": checks}
    checks.append({
        "name": "passage_question",
        "passed": "12,300" in reply2 or "12300" in reply2.replace(",", ""),
        "reply": reply2.strip()[:200],
        "expected": TEST_EXPECTED,
    })
    return {
        "ok": all(c["passed"] for c in checks),
        "model": model,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# HTTP endpoints — wired into the app by backend/ora_dot/api/__init__.py.
# ---------------------------------------------------------------------------

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import audit
from .config import Settings
from .database import Database
from .models import OllamaAdapter

autopilot_router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _adapter(request: Request) -> OllamaAdapter:
    return request.app.state.adapter


@autopilot_router.get("/api/autopilot/status")
def get_autopilot_status(request: Request):
    """Hardware + Ollama + disk + ONE recommendation + ONE fallback.

    Read-only: no download, no Ollama change, no settings change.
    """
    return autopilot_status(_settings(request).ollama_url)


class DownloadRequest(BaseModel):
    model: str
    consent: bool = False


@autopilot_router.post("/api/autopilot/download")
def download_model_endpoint(body: DownloadRequest, request: Request):
    """Download a catalog model — ONLY with explicit user consent.

    The UI must show the size and the free disk (from /api/autopilot/status)
    before asking. The model must be one Autopilot recommends — no
    arbitrary model names are pulled.
    """
    if not body.consent:
        return JSONResponse(
            {"ok": False,
             "error": "download needs your consent: confirm the model, "
                      "its size, and the free disk first"},
            status_code=400,
        )
    if body.model not in CATALOG:
        return JSONResponse(
            {"ok": False,
             "error": f"unknown model {body.model!r}; Autopilot only "
                      f"downloads: {', '.join(CATALOG)}"},
            status_code=400,
        )
    settings = _settings(request)
    disk = detect_disk()
    cand = CATALOG[body.model]
    if disk["free_bytes"] < cand["size_bytes"] + DISK_HEADROOM_BYTES:
        return JSONResponse(
            {"ok": False,
             "error": f"not enough free disk for {body.model}: needs "
                      f"{round((cand['size_bytes'] + DISK_HEADROOM_BYTES) / GB, 1)} GB, "
                      f"has {disk['free_gb']} GB free"},
            status_code=409,
        )
    progress: dict = {"status": "starting", "completed": 0, "total": 0}

    def _on_progress(p: dict) -> None:
        progress.update(p)

    try:
        result = pull_model(settings.ollama_url, body.model,
                            on_progress=_on_progress)
    except PullError as e:
        audit.log_event(_db(request), actor="user", kind="autopilot",
                        action="download", target=body.model,
                        detail=str(e)[:300], status="fail")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)
    audit.log_event(_db(request), actor="user", kind="autopilot",
                    action="download", target=body.model,
                    detail=f"pulled in {result['seconds']}s, "
                           f"{result['attempts']} attempt(s)", status="ok")
    result["progress"] = progress
    return result


class VerifyRequest(BaseModel):
    model: str


@autopilot_router.post("/api/autopilot/verify")
def verify_model_endpoint(body: VerifyRequest, request: Request):
    """REAL generation check after a download: a short reply, then a
    passage-based question answered from a test document. No download
    counts as done until this passes.
    """
    if body.model not in CATALOG:
        return JSONResponse(
            {"ok": False,
             "error": f"unknown model {body.model!r}"},
            status_code=400,
        )
    adapter = _adapter(request)

    def _chat(messages, model=None):
        return adapter.chat(messages, model=model)

    result = verify_model(_chat, body.model)
    audit.log_event(_db(request), actor="user", kind="autopilot",
                    action="verify", target=body.model,
                    detail="passed" if result["ok"] else "failed",
                    status="ok" if result["ok"] else "fail")
    return result
