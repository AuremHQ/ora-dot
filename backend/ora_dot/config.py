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


@dataclass
class Settings:
    data_dir: Path = field(default_factory=_default_data_dir)
    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3:8b"
    host: str = "127.0.0.1"
    port: int = 8898
    workdir: Path = field(default_factory=Path.home)
    # Mission Phase 4: purana max_tool_rounds=5 hard cap gaya. Ab
    # goal-scoped budget hai — rounds_max default 60, time budget bhi
    # (Qwen slow hai, isliye 1 ghanta). .dot/state.json ka budget
    # (tasks/budget/evidence schema) in defaults ko override karta hai.
    # Env: ORA_DOT_MISSION_ROUNDS_MAX /
    # ORA_DOT_MISSION_TIME_BUDGET_SECONDS / ORA_DOT_MISSION_STATE_PATH.
    mission_rounds_max: int = 60
    mission_time_budget_seconds: float = 3600.0
    mission_state_path: str = ""
    chat_timeout_seconds: float = 300.0
    tool_timeout_seconds: int = 60
    # Phase 4: the isolated browser worker. Downloads land in
    # <data_dir>/downloads; the worker's Chromium profile lives in
    # <data_dir>/browser-profile. Both are derived, not configured.
    browser_timeout_seconds: int = 120
    # The browser window SHOWS by default (Dec 15: GitHub opened
    # headless, the user could not see it or finish a 2FA login).
    # Set ORA_DOT_BROWSER_HEADED=0 only on a machine with no desktop.
    browser_headed: bool = True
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
    # several tools, mission budget ke rounds ke andar).
    browser_agent_max_turns: int = 12
    # Browser engine behind the Playwright worker: which browser
    # binary the worker drives. "chromium" (default) launches the
    # Playwright-bundled Chromium; "obscura" starts `obscura serve`
    # and connects over CDP instead — no Chrome/Node needed, and a
    # Windows zip ships, so it runs on Teji's PC. Any other value
    # behaves as "chromium". Obscura is opt-in (env
    # ORA_DOT_BROWSER_ENGINE); any Obscura start/connect failure
    # falls back to Chromium and the start reply says so. The worker
    # pins Obscura v0.2.8 (version + binary checksum) — see
    # browser_worker.py.
    browser_engine: str = "chromium"
    # Optional path to the `obscura` binary (env
    # ORA_DOT_OBSCURA_PATH). Empty means `obscura` on PATH — the
    # normal case on a real PC. Set it only when the binary lives
    # somewhere unusual.
    obscura_path: str = ""
    # Dot v2: the scheduler loop (scheduled tasks run on their own).
    # P0: ON by default for desktop/Windows launches — the
    # scheduler-breaks-pytest claim was refuted (215/0/8 with the
    # scheduler on, zero "database is locked"), and tests force it
    # off via tests/conftest.py (ORA_DOT_SCHEDULER=0).
    scheduler_enabled: bool = True
    scheduler_poll_seconds: int = 60
    # Phase 2 (triggers): how often Dot polls Gmail for trigger
    # mail, in seconds — 900 (15 min) is MausBot's cadence. Only
    # matters while Dot is open; event triggers never fire with
    # Dot closed. Env: ORA_DOT_GMAIL_POLL_SECONDS.
    gmail_poll_seconds: int = 900
    # Phase 4 (connected apps): Google Calendar upcoming-event
    # reminders surface in chat on their own. Poll cadence in
    # seconds (300 = 5 min — finer than Gmail's, a reminder an
    # hour ahead must not land 15 minutes late) and how far ahead
    # of an event's start the line lands, in minutes (60).
    # Env: ORA_DOT_CALENDAR_POLL_SECONDS /
    # ORA_DOT_CALENDAR_REMINDER_LEAD_MINUTES.
    calendar_poll_seconds: int = 300
    calendar_reminder_lead_minutes: int = 60
    # Drop Inbox pilot: the one user-chosen local folder (read-only).
    # Empty = NOT SET — a placeholder Teji fills in; Dot never invents
    # a path on his PC. Env: ORA_DOT_DROP_INBOX_FOLDER.
    drop_inbox_folder: str = ""
    # Gmail connector (lane G): the user's OWN Google OAuth client
    # (desktop-app credentials from Google Cloud Console). Empty =
    # not configured — Gmail reports "not_configured" with the setup
    # steps instead of failing. Google Calendar (8.2, Phase 4)
    # reuses this same client + account with its own consent.
    # Env: ORA_DOT_GOOGLE_CLIENT_ID /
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
    num_ctx: int = 16384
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
    context_reserve_tokens: int = 4096
    # How long Ollama keeps the model in memory after a call. A cold
    # load cost 20.4 s on the first message (Dec 15 live numbers), so
    # the default is 30 minutes. Env: ORA_DOT_KEEP_ALIVE (e.g. 5m, 2h,
    # 90s, or -1 for "never unload"); anything else is ignored.
    keep_alive: str = "30m"
    # M0: the global MCP switch. Off = no MCP tool is offered or run.
    # Env: ORA_DOT_MCP_ENABLED.
    mcp_enabled: bool = True
    # Load the model in the background when Dot starts, so the first
    # message does not wait for it. Env: ORA_DOT_WARM_MODEL=0 turns it
    # off (tests, a PC that should stay idle).
    warm_model_on_start: bool = True
    # G4 (multi-user): tunnel hop jiske forwarded headers maane
    # jayein, comma-separated IP/CIDR. Khaali = koi proxy trusted
    # nahi (default, fail closed). Teji ke setup me ye VPS ka
    # Tailscale address hai jahan se Caddy PC ko connect karta hai.
    # Env: ORA_DOT_TRUSTED_PROXIES. Galat value = koi trusted nahi.
    trusted_proxies: str = ""
    # G5 (multi-user): encrypted daily backup folder. Khaali =
    # <data_dir>/backups-multiuser. Backup tabhi chalta hai jab
    # owner ne passphrase set ki ho (multiuser_backup CLI) —
    # passphrase bina plain backup kabhi nahi banta.
    # Env: ORA_DOT_MU_BACKUP_DIR.
    mu_backup_dir: str = ""
    # Sentinel hooks (Lane B wiring): automatic observe-only
    # feeding of Sentinel S0 from exception handlers, logging,
    # health, tool results, chat failures and startup config
    # drift. Default OFF (new-flag rule); env
    # ORA_DOT_SENTINEL_HOOKS=1 turns it on. The owner sentinel
    # API (digest/pause/resume/events) is not gated by this.
    sentinel_hooks_enabled: bool = False
    # Sentinel S1 auto-fix caller: background sweep of waiting
    # jobs -> model proposal -> RED/GREEN gates -> DRAFT PR only
    # (never merge). Default OFF (new-flag rule); env
    # ORA_DOT_SENTINEL_AUTOFIX=1 turns it on. Owner manual
    # POST /api/sentinel/run-once works regardless. Poll floor
    # 10s, default 300s (a fix run is model + pytest, minutes).
    sentinel_autofix_enabled: bool = False
    sentinel_autofix_poll_seconds: int = 300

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
        if v := _pick("ORA_DOT_BROWSER_HEADED"):
            s.browser_headed = v.strip().lower() not in ("0", "false", "no")
        if v := _pick("ORA_DOT_PUBLIC_URL"):
            s.public_url = v.rstrip("/")
        if v := _pick("ORA_DOT_BROWSER_DRIVER"):
            s.browser_driver = v.strip().lower()
        if v := _pick("ORA_DOT_BROWSER_EXECUTABLE"):
            s.browser_executable = v.strip()
        if v := _pick("ORA_DOT_BROWSER_ENGINE"):
            s.browser_engine = v.strip().lower()
        if v := _pick("ORA_DOT_OBSCURA_PATH"):
            s.obscura_path = v.strip()
        if v := _pick("ORA_DOT_BROWSER_AGENT_MAX_TURNS"):
            s.browser_agent_max_turns = int(v)
        if v := _pick("ORA_DOT_MISSION_ROUNDS_MAX"):
            try:
                s.mission_rounds_max = max(1, int(v))
            except ValueError:
                pass
        if v := _pick("ORA_DOT_MISSION_TIME_BUDGET_SECONDS"):
            try:
                s.mission_time_budget_seconds = max(1.0, float(v))
            except ValueError:
                pass
        if v := _pick("ORA_DOT_MISSION_STATE_PATH"):
            s.mission_state_path = v.strip()
        if _pick("ORA_DOT_SCHEDULER") == "1":
            s.scheduler_enabled = True
        elif _pick("ORA_DOT_SCHEDULER") == "0":
            s.scheduler_enabled = False
        if v := _pick("ORA_DOT_GMAIL_POLL_SECONDS"):
            try:
                s.gmail_poll_seconds = max(60, int(v))
            except ValueError:
                pass
        if v := _pick("ORA_DOT_CALENDAR_POLL_SECONDS"):
            try:
                s.calendar_poll_seconds = max(60, int(v))
            except ValueError:
                pass
        if v := _pick("ORA_DOT_CALENDAR_REMINDER_LEAD_MINUTES"):
            try:
                s.calendar_reminder_lead_minutes = max(5, min(1440, int(v)))
            except ValueError:
                pass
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
                parsed_ctx = int(v)
            except ValueError:
                parsed_ctx = None
            # Dec 16 drift: local.env still pinned the old 12288
            # wall (prompt 11,903 tokens against ctx 12,288, first
            # token 72s/timeouts on Qwen4-35B, whose tier is 32768).
            # That exact stale pin from local.env is ignored so the
            # per-model tier applies; a real environment variable
            # (Teji's live word) and any other local.env value are
            # honoured exactly as before.
            stale_pin = (parsed_ctx == 12288
                         and "ORA_DOT_NUM_CTX" not in os.environ)
            if parsed_ctx is not None and not stale_pin:
                # Never below 1024: a smaller window cannot hold the
                # system prompt + a useful slice of history.
                s.num_ctx = max(1024, parsed_ctx)
                s.num_ctx_explicit = True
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
        if v := _pick("ORA_DOT_KEEP_ALIVE"):
            v = v.strip()
            if re.fullmatch(r"-1|\d{1,6}[smh]", v):
                s.keep_alive = v
        if (v := _pick("ORA_DOT_MCP_ENABLED")) is not None:
            s.mcp_enabled = v.strip().lower() not in (
                "0", "false", "no", "off")
        if (v := _pick("ORA_DOT_WARM_MODEL")) is not None:
            s.warm_model_on_start = v.strip().lower() not in (
                "0", "false", "no", "off")
        if v := _pick("ORA_DOT_TRUSTED_PROXIES"):
            s.trusted_proxies = v.strip()
        if v := _pick("ORA_DOT_MU_BACKUP_DIR"):
            s.mu_backup_dir = v.strip()
        if (v := _pick("ORA_DOT_SENTINEL_HOOKS")) is not None:
            s.sentinel_hooks_enabled = v.strip().lower() not in (
                "0", "false", "no", "off", "")
        if (v := _pick("ORA_DOT_SENTINEL_AUTOFIX")) is not None:
            s.sentinel_autofix_enabled = v.strip().lower() not in (
                "0", "false", "no", "off", "")
        if v := _pick("ORA_DOT_SENTINEL_AUTOFIX_POLL_SECONDS"):
            try:
                s.sentinel_autofix_poll_seconds = max(10, int(v))
            except ValueError:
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
        return s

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
            # Dec 15 (Teji): no small token cap on a local model.
            # The old big-model tier (4096) cut replies mid-sentence:
            # live prompt 12,058 + generated 229 hit the 12,288 wall.
            if size_b <= 2:
                return 32768
            if size_b <= 9:
                return 16384
            return 32768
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
