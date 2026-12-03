"""Settings for ORA dot. Everything is overridable by environment variable.

Defaults are for the local machine: Ollama on localhost, model qwen3:8b
(same as the harness), data in the repo's data/ dir on the VM.
A real install points ORA_DOT_DATA_DIR at the app-data folder.
"""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path


def _parse_size_b(text: str | None) -> float | None:
    """Parameter count in billions from "8.19B" or "qwen3:8b".
    None when there is no size hint to read."""
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*b\b", text, re.IGNORECASE)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None



def _default_data_dir() -> Path:
    # <repo>/data by default; override with ORA_DOT_DATA_DIR.
    # config.py is at <repo>/backend/ora_dot/config.py -> parents[2] is <repo>.
    return Path(__file__).resolve().parents[2] / "data"


# ---------------------------------------------------------------------------
# X2 — resource arbiter: tier budgets + Ollama server settings (contract §7)
# ---------------------------------------------------------------------------

GiB = 1024 ** 3
MiB = 1024 ** 2

# KV cache bytes per element: f16 = 2 B, q8_0 = 1 B (~half of f16),
# q4_0 = 0.5 B (~a quarter). (Contract §7.)
_KV_BYTES_PER_ELEMENT: dict[str, float] = {
    "f16": 2.0, "q8_0": 1.0, "q4_0": 0.5}

# Keep-alive values Ollama accepts: "0" (unload at once) or a
# number plus a unit (s/m/h), e.g. "5m", "1h".
_KEEP_ALIVE_RE = re.compile(r"^(0|\d+[smh])$")

# VRAM totals per tier (contract §7). "cpu" has no GPU total — its
# budget comes from the system RAM size the caller passes in.
_TIER_TOTALS: dict[str, int] = {
    "4gb": 4 * GiB, "6gb": 6 * GiB, "8gb": 8 * GiB,
    "12gb": 12 * GiB, "16gb": 16 * GiB, "24gb": 24 * GiB}

# qwen3:8b reference numbers (L6: the brain stays qwen3:8b).
_QWEN3_8B_WEIGHTS = 5_200_000_000
_SD15_MEDIA_BYTES = 2 * GiB


def tier_for_total_vram(total_vram_bytes) -> str:
    """The tier for a GPU's total VRAM (contract §7).

    None / 0 / negative / non-numeric means no usable GPU, so
    "cpu". Boundaries are inclusive: exactly 8 GiB is the 8 GB tier.
    """
    if isinstance(total_vram_bytes, bool) \
            or not isinstance(total_vram_bytes, (int, float)):
        return "cpu"
    if total_vram_bytes <= 0:
        return "cpu"
    if total_vram_bytes <= 4 * GiB:
        return "4gb"
    if total_vram_bytes <= 6 * GiB:
        return "6gb"
    if total_vram_bytes <= 8 * GiB:
        return "8gb"
    if total_vram_bytes <= 12 * GiB:
        return "12gb"
    if total_vram_bytes <= 16 * GiB:
        return "16gb"
    return "24gb"


def kv_cache_bytes(num_ctx, kv_cache_type, *, layers=36, kv_heads=8,
                   head_dim=128) -> int:
    """KV-cache bytes for a context window.

    KV bytes = 2 * layers * kv_heads * head_dim * bytes_per_elem *
    num_ctx. The defaults (36 layers, 8 KV heads, 128 head dim) are
    qwen3:8b's published dims (L6). Raises ValueError on a bad
    window or an unknown KV type — never silently guesses.
    """
    if isinstance(num_ctx, bool) or not isinstance(num_ctx, int):
        raise ValueError(  # noqa: TRY004 — X2 tests require ValueError
            f"num_ctx must be an int, got {num_ctx!r}")
    if num_ctx < 0:
        raise ValueError(f"num_ctx must not be negative, got {num_ctx}")
    if kv_cache_type not in _KV_BYTES_PER_ELEMENT:
        raise ValueError(
            f"unknown kv_cache_type {kv_cache_type!r}; "
            "expected one of f16, q8_0, q4_0")
    per_token = (2 * layers * kv_heads * head_dim
                 * _KV_BYTES_PER_ELEMENT[kv_cache_type])
    return int(per_token * num_ctx)


def tier_budget(tier, *, num_ctx=12288, kv_cache_type="f16",
                weights_bytes=_QWEN3_8B_WEIGHTS,
                media_bytes=_SD15_MEDIA_BYTES,
                total_bytes=None) -> dict:
    """The VRAM budget for one tier (contract §7).

    The budget is computed at num_ctx 12288 (L3) unless told
    otherwise. Safety margin = max(512 MiB, 5% of the tier total).
    ``fits_llm`` means weights + KV + margin fit; ``fits_llm_plus_
    media`` means weights + KV + media model + margin fit. "cpu"
    needs ``total_bytes`` (the system RAM size) and raises
    ValueError without it. Bad inputs fail loudly, never silently.
    """
    if not isinstance(tier, str) or (
            tier not in _TIER_TOTALS and tier != "cpu"):
        raise ValueError(f"unknown tier {tier!r}")
    if isinstance(num_ctx, bool) or not isinstance(num_ctx, int) \
            or num_ctx <= 0:
        raise ValueError(f"num_ctx must be a positive int, got {num_ctx!r}")
    if isinstance(weights_bytes, bool) \
            or not isinstance(weights_bytes, int) or weights_bytes < 0:
        raise ValueError(
            f"weights_bytes must be a non-negative int, got {weights_bytes!r}")
    if isinstance(media_bytes, bool) \
            or not isinstance(media_bytes, int) or media_bytes < 0:
        raise ValueError(
            f"media_bytes must be a non-negative int, got {media_bytes!r}")
    kv_bytes = kv_cache_bytes(num_ctx, kv_cache_type)
    if tier == "cpu":
        if isinstance(total_bytes, bool) \
                or not isinstance(total_bytes, int) or total_bytes <= 0:
            raise ValueError(
                "tier 'cpu' needs total_bytes (system RAM size)")
        total = total_bytes
    else:
        total = _TIER_TOTALS[tier]
    safety_margin = max(512 * MiB, int(total * 0.05))
    used = weights_bytes + kv_bytes + media_bytes
    return {
        "tier": tier,
        "total_bytes": total,
        "weights_bytes": weights_bytes,
        "kv_bytes": kv_bytes,
        "media_bytes": media_bytes,
        "safety_margin_bytes": safety_margin,
        "used_bytes": used,
        "free_bytes": total - safety_margin - used,
        "fits_llm": (weights_bytes + kv_bytes + safety_margin) <= total,
        "fits_llm_plus_media": (used + safety_margin) <= total,
    }


def ollama_settings_for_tier(tier) -> dict:
    """The Ollama server settings for one tier (contract §7).

    max_loaded_models is 1 on tiers <= 8 GB and stays 1 on larger
    tiers too until a measurement proves more is safe;
    num_parallel is 1 unless measured. Raises ValueError on an
    unknown tier.
    """
    if not isinstance(tier, str) or (
            tier not in _TIER_TOTALS and tier != "cpu"):
        raise ValueError(f"unknown tier {tier!r}")
    return {
        "flash_attention": True,
        "kv_cache_type": "f16",
        "max_loaded_models": 1,
        "num_parallel": 1,
        "keep_alive": "5m",
    }


@dataclass
class Settings:
    data_dir: Path = _default_data_dir()
    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3:8b"
    host: str = "127.0.0.1"
    port: int = 8898
    workdir: Path = Path.home()
    max_tool_rounds: int = 5
    chat_timeout_seconds: float = 300.0
    tool_timeout_seconds: int = 60
    # Phase 4: the isolated browser worker. Downloads land in
    # <data_dir>/downloads; the worker's Chromium profile lives in
    # <data_dir>/browser-profile. Both are derived, not configured.
    browser_timeout_seconds: int = 60
    # Phase 5: the public address the phone reaches the app at — a
    # tunnel URL (like the harness mobile link) or a LAN address.
    # Empty means "this machine only": the pairing QR then shows the
    # loopback URL, which works for on-device testing but not for a
    # real phone. Set ORA_DOT_PUBLIC_URL to the tunnel URL to pair a
    # phone for real.
    public_url: str = ""
    # Browser agent: which driver runs the browser tools.
    # "playwright" (default) is the isolated Playwright worker.
    # "browser-use" is the browser-use Browser+Repl driver (local
    # Chrome over CDP). It stays behind this switch until it proves
    # out live on a real PC.
    browser_driver: str = "playwright"
    # Optional path to the Chrome/Chromium binary for the browser-use
    # driver (env ORA_DOT_BROWSER_EXECUTABLE). Empty means "whatever
    # Chrome is installed" — the normal case on a real PC. Set it only
    # when Chrome lives somewhere unusual (e.g. Playwright's cached
    # Chromium on a test machine).
    browser_executable: str = ""
    # Browser agent: max model turns per run (each turn may call
    # several tools, up to max_tool_rounds each).
    browser_agent_max_turns: int = 12
    # Dot v2: the scheduler loop (scheduled tasks run on their own).
    # P0: ON by default for desktop/Windows launches — the
    # scheduler-breaks-pytest claim was refuted (215/0/8 with the
    # scheduler on, zero "database is locked"), and tests force it
    # off via tests/conftest.py (ORA_DOT_SCHEDULER=0).
    scheduler_enabled: bool = True
    scheduler_poll_seconds: int = 60
    # Drop Inbox pilot: the one user-chosen local folder (read-only).
    # Empty = NOT SET — a placeholder Teji fills in; Dot never invents
    # a path on his PC. Env: ORA_DOT_DROP_INBOX_FOLDER.
    drop_inbox_folder: str = ""
    # Gmail connector (lane G): the user's OWN Google OAuth client
    # (desktop-app credentials from Google Cloud Console). Empty =
    # not configured — Gmail reports "not_configured" with the setup
    # steps instead of failing. Env: ORA_DOT_GOOGLE_CLIENT_ID /
    # ORA_DOT_GOOGLE_CLIENT_SECRET (or local.env). The secret is a
    # credential: it lives in env/local.env only, never in code, the
    # database, or a log.
    google_client_id: str = ""
    google_client_secret: str = ""
    # GitHub read tool (T5-read, dot-gaps gap 5a): the fine-grained
    # PAT Teji creates from his personal account, scoped to ONLY
    # the necessary repos. Env: GITHUB_TOKEN (or local.env). The
    # token is a credential: it lives in env/local.env only, never
    # in code, the database, or a log. Empty = not connected — the
    # tool says so plainly instead of inventing repo data. The
    # token does not exist yet; the read tool needs no approval.
    github_token: str = ""
    # GitHub write tool (A0 scope audit, dot-gaps gap 5a): the repos
    # whose visibility Dot may change — Teji names them, nobody
    # else. Env: GITHUB_VISIBILITY_REPOS, comma-separated, e.g.
    # "ora-dot,Aurem". Empty = fail closed: EVERY visibility change
    # is refused until Teji names repos. The PAT's own scope is the
    # other boundary (Administration only on these repos); the
    # allowlist is the code-level one, so a PAT scoped to "all
    # repositories" cannot widen what Dot may do. Reads are NOT
    # allowlisted — the PAT's read scope governs those.
    github_visibility_repos: frozenset = field(default_factory=frozenset)
    # Lane A (Dot v2 streaming + context): the context window the
    # model is asked for on every chat call, in tokens. Ollama reads
    # num_ctx ONLY from the request's `options` object (a top-level
    # num_ctx is ignored) — models.py puts it there. Default 8192:
    # big enough for the capped history the agent sends, small enough
    # for qwen3:8b + KV cache on an 8 GB GPU. Env: ORA_DOT_NUM_CTX.
    # The agent never sends more than this (minus the reply reserve)
    # in one prompt — when the history would overflow, the oldest
    # turns are summarised, never hard-failed. See context.py.
    num_ctx: int = 8192
    # True when ORA_DOT_NUM_CTX was explicitly set (from_env) or a
    # caller set num_ctx by hand: an explicit window beats the
    # per-model size tiers in num_ctx_for(). The default 8192 is not
    # explicit — it is just the fallback when nothing sizes the model.
    num_ctx_explicit: bool = False
    # Part E G28: num_ctx PER MODEL, not one constant for all. An
    # 8b model and a 1.7b model do not have the same window on an
    # 8 GB GPU: the small model leaves room for a big KV cache, the
    # big model does not. Overrides (exact model name, or a family
    # prefix like "qwen3") come from ORA_DOT_MODEL_NUM_CTX as JSON,
    # e.g. {"qwen3:8b": 8192, "qwen3:14b": 4096}. Without an
    # override, num_ctx_for() sizes by parameter count (see below);
    # num_ctx above stays the fallback for a model with no size hint.
    model_num_ctx: dict[str, int] = field(default_factory=dict)
    # GPU layers for the model (10.11 quant / GPU-layer picker).
    # -1 = Auto (Ollama decides — the normal case), 0 = CPU only,
    # 999 = all layers on the GPU. Env: ORA_DOT_NUM_GPU.
    num_gpu: int = -1
    # Tokens held back from the context budget for the reply itself,
    # so a full history cannot starve the answer. Env:
    # ORA_DOT_CONTEXT_RESERVE_TOKENS.
    context_reserve_tokens: int = 1024
    # X2 (resource arbiter): the Ollama server settings Dot owns.
    # Env: OLLAMA_FLASH_ATTENTION / OLLAMA_KV_CACHE_TYPE /
    # OLLAMA_MAX_LOADED_MODELS / OLLAMA_NUM_PARALLEL / OLLAMA_KEEP_ALIVE.
    # KV cache type f16 is the default; q8_0 is ~half the KV memory
    # of f16 and q4_0 ~a quarter (contract §7). Keep-alive "0"
    # unloads a model at once; the default "5m" keeps it loaded for
    # five minutes after the last use.
    ollama_flash_attention: bool = True
    ollama_kv_cache_type: str = "f16"
    ollama_max_loaded_models: int = 1
    ollama_num_parallel: int = 1
    ollama_keep_alive: str = "5m"
    @staticmethod
    def _load_local_env(data_dir: Path) -> dict[str, str]:
        """A gitignored local.env that survives updates: values set
        here (ORA_DOT_HOST, ORA_DOT_PUBLIC_URL, ...) outlive a
        ``git pull`` that would overwrite run.sh / defaults. Loaded
        from <repo>/local.env first, then <data_dir>/local.env
        (data wins). Only KEY=VALUE lines, # comments, no exports,
        no quoting tricks. A real environment variable always wins
        over local.env. Returns {} when neither file exists.
        """
        found: dict[str, str] = {}
        repo_root = Path(__file__).resolve().parents[2]
        for path in (repo_root / "local.env", data_dir / "local.env"):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip().strip("\"'")
                if key:
                    found[key] = value
        return found

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        # local.env first (lowest priority after defaults), then the
        # real environment on top. _load_local_env needs the data dir
        # — which the env itself may override — so resolve the data
        # dir first, then load local.env for that dir.
        if v := os.environ.get("ORA_DOT_DATA_DIR"):
            s.data_dir = Path(v)
        local = cls._load_local_env(s.data_dir)

        def _pick(key: str) -> str | None:
            if key in os.environ:
                return os.environ[key]
            return local.get(key)

        if v := _pick("ORA_DOT_DATA_DIR"):
            s.data_dir = Path(v)
        if v := _pick("ORA_DOT_OLLAMA_URL"):
            s.ollama_url = v.rstrip("/")
        if v := _pick("ORA_DOT_MODEL"):
            s.model = v
        if v := _pick("ORA_DOT_HOST"):
            s.host = v
        if v := _pick("ORA_DOT_PORT"):
            s.port = int(v)
        if v := _pick("ORA_DOT_WORKDIR"):
            s.workdir = Path(v)
        if v := _pick("ORA_DOT_BROWSER_TIMEOUT"):
            s.browser_timeout_seconds = int(v)
        if v := _pick("ORA_DOT_PUBLIC_URL"):
            s.public_url = v.rstrip("/")
        if v := _pick("ORA_DOT_BROWSER_DRIVER"):
            s.browser_driver = v.strip().lower()
        if v := _pick("ORA_DOT_BROWSER_EXECUTABLE"):
            s.browser_executable = v.strip()
        if v := _pick("ORA_DOT_BROWSER_AGENT_MAX_TURNS"):
            s.browser_agent_max_turns = int(v)
        if _pick("ORA_DOT_SCHEDULER") == "1":
            s.scheduler_enabled = True
        elif _pick("ORA_DOT_SCHEDULER") == "0":
            s.scheduler_enabled = False
        if v := _pick("ORA_DOT_DROP_INBOX_FOLDER"):
            s.drop_inbox_folder = v
        if v := _pick("ORA_DOT_GOOGLE_CLIENT_ID"):
            s.google_client_id = v
        if v := _pick("ORA_DOT_GOOGLE_CLIENT_SECRET"):
            s.google_client_secret = v
        if v := _pick("GITHUB_TOKEN"):
            s.github_token = v
        if v := _pick("GITHUB_VISIBILITY_REPOS"):
            s.github_visibility_repos = frozenset(
                part.strip() for part in v.split(",") if part.strip())
        if v := _pick("ORA_DOT_NUM_CTX"):
            try:
                # Never below 1024: a smaller window cannot hold the
                # system prompt + a useful slice of history.
                s.num_ctx = max(1024, int(v))
                s.num_ctx_explicit = True
            except ValueError:
                pass
        if v := _pick("ORA_DOT_MODEL_NUM_CTX"):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, dict):
                    s.model_num_ctx = {
                        str(k): max(1024, int(val))
                        for k, val in parsed.items()
                    }
            except (ValueError, TypeError):
                pass
        if v := _pick("ORA_DOT_NUM_GPU"):
            try:
                s.num_gpu = int(v)
            except ValueError:
                pass
        if v := _pick("ORA_DOT_CONTEXT_RESERVE_TOKENS"):
            try:
                s.context_reserve_tokens = max(0, int(v))
            except ValueError:
                pass
        # X2 Ollama server settings (contract §7). Parsing is
        # forgiving by design: an unrecognised value falls back to
        # the default instead of crashing startup.
        if (raw := _pick("OLLAMA_FLASH_ATTENTION")) is not None:
            s.ollama_flash_attention = (
                raw.strip().lower() not in {"0", "false", "no", "off"})
        if (raw := _pick("OLLAMA_KV_CACHE_TYPE")) is not None:
            v = raw.strip().lower()
            s.ollama_kv_cache_type = (
                v if v in _KV_BYTES_PER_ELEMENT else "f16")
        if (raw := _pick("OLLAMA_MAX_LOADED_MODELS")) is not None:
            try:
                s.ollama_max_loaded_models = max(1, int(raw.strip()))
            except ValueError:
                s.ollama_max_loaded_models = 1
        if (raw := _pick("OLLAMA_NUM_PARALLEL")) is not None:
            try:
                s.ollama_num_parallel = max(1, int(raw.strip()))
            except ValueError:
                s.ollama_num_parallel = 1
        if (raw := _pick("OLLAMA_KEEP_ALIVE")) is not None:
            v = raw.strip()
            s.ollama_keep_alive = (
                v if _KEEP_ALIVE_RE.match(v) else "5m")
        return s

    def ollama_server_env(self) -> dict[str, str]:
        """The five OLLAMA_* server variables, as strings, for
        spawning or configuring the Ollama server (contract §7)."""
        return {
            "OLLAMA_FLASH_ATTENTION": "1" if self.ollama_flash_attention else "0",
            "OLLAMA_KV_CACHE_TYPE": self.ollama_kv_cache_type,
            "OLLAMA_MAX_LOADED_MODELS": str(self.ollama_max_loaded_models),
            "OLLAMA_NUM_PARALLEL": str(self.ollama_num_parallel),
            "OLLAMA_KEEP_ALIVE": self.ollama_keep_alive,
        }

    def num_ctx_for(self, model: str | None,
                    parameter_size: str | None = None) -> int:
        """The context window for one model (Part E G28).

        Priority: exact-name override, then family-prefix override
        ("qwen3" covers "qwen3:8b"), then an explicitly set global
        num_ctx (ORA_DOT_NUM_CTX — Teji's word beats the heuristic),
        then size tiers from the parameter count, then the global
        num_ctx. The size comes from the model name ("qwen3:8b" ->
        8, "qwen3:1.7b" -> 1.7) or from Ollama's /api/tags
        details.parameter_size ("8.19B"). The tiers are a VRAM
        heuristic for an 8 GB GPU, not a benchmark: a small model
        leaves room for a large KV cache, a big model's weights
        leave little. Teji can set exact values with
        ORA_DOT_MODEL_NUM_CTX.
        """
        name = (model or "").strip()
        for key in (name, name.split(":")[0]):
            if key and key in self.model_num_ctx:
                return self.model_num_ctx[key]
        if self.num_ctx_explicit:
            return self.num_ctx
        size_b = _parse_size_b(parameter_size) or _parse_size_b(name)
        if size_b is not None:
            if size_b <= 2:
                return 32768
            if size_b <= 9:
                return 8192
            return 4096
        return self.num_ctx

    @property
    def base_url(self) -> str:
        """The address the pairing QR points at: the public URL when
        one is configured, else this machine's loopback address."""
        if self.public_url:
            return self.public_url
        return f"http://127.0.0.1:{self.port}"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ora.sqlite3"

    @property
    def downloads_dir(self) -> Path:
        return self.data_dir / "downloads"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def browser_use_workspace(self) -> Path:
        """Where browser-use keeps its REPL cells and downloads for
        a run. Cell files persist here — Dot never writes a secret
        into a cell (credentials go through type_secret placeholders),
        so nothing sensitive lands on disk."""
        return self.data_dir / "browser-use-workspace"

    @property
    def demo_base_url(self) -> str:
        """The demo invoice portal Dot serves itself, on loopback.
        Only the browser-use driver may open loopback URLs, and only
        this exact base URL — the Playwright worker keeps its
        public-URLs-only rule."""
        return f"http://127.0.0.1:{self.port}/demo/invoices"


settings = Settings.from_env()
