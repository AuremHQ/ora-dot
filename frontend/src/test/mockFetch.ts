// Shared fetch stub for frontend tests.
//
// The real api module (src/api/client.ts) talks to the backend through
// global fetch. These tests stub fetch so the app can render without a
// live backend. `healthy()` answers every endpoint the app calls on
// mount with a minimal valid shape; `failing()` answers every request
// with HTTP 500 so the api module's own error path runs (req() throws
// "HTTP 500 on <path>: <detail>", and App shows it in the .error UI).
//
// Only the shapes the app actually reads on mount are listed; anything
// else answers `{}` with ok:true so a new mount-time call does not crash
// the test — add its real shape here when a test needs it.

function mockResponse(body: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    clone: () => mockResponse(body, ok, status),
    json: async () => body,
  } as Response;
}

const HEALTHY: Record<string, unknown> = {
  "/api/health": {
    status: "ok",
    model: "qwen3:8b",
    ollama_available: true,
    ollama_url: "http://127.0.0.1:11434",
    audit_events: 0,
  },
  "/api/autonomy/mode": { mode: "off", label: "Off", modes: [] },
  "/api/setup/status": { setup_done: true, owner: null },
  "/api/skills": { skills: [] },
  "/api/browser-agent/active": { count: 0, runs: [] },
  // Phase 1 (bot roster): the roster on mount — the main bot only
  // in the stub, so the App smoke test renders one row.
  "/api/bots": {
    bots: [
      {
        id: "main",
        name: "Dot",
        job: "General assistant",
        instructions: "",
        model: "",
        skills: [],
        created_at: "2026-12-10T00:00:00Z",
        updated_at: "2026-12-10T00:00:00Z",
      },
    ],
  },
  "/api/models": { models: [] },
  "/api/audit": { events: [], total: 0 },
  "/api/approvals": { approvals: [] },
  "/api/tasks": { tasks: [] },
  "/api/drafts": { drafts: [] },
  "/api/triggers/events": { events: [] },
  "/api/scheduler/windows-status": {
    ok: true,
    supported: false,
    reason: "not windows",
    enabled_tasks: 0,
    windows_tasks: [],
  },
  "/api/drop-inbox/status": {
    configured: false,
    folder: "",
    folder_set_by: "",
    enabled: false,
    supported_types: [],
    new_count: 0,
    exports_dir: "",
  },
  "/api/hello/status": {
    available: false,
    available_reason: "not windows",
    platform: "linux",
    hello_approvals: false,
    hello_vault: false,
    recall_opt_in: false,
    vault_locked: false,
    vault_unlocked: false,
  },
  "/api/desktop/status": {
    ok: true,
    hotkey: "",
    ptt_hotkey: "",
    pinned: false,
    companion_alive: false,
    companion_hotkey: "",
    companion_ptt_hotkey: "",
  },
  "/api/conversations": { conversations: [] },
  "/api/projects": { projects: [] },
  "/api/notifications": {
    notifications: [],
    quiet_hours_active: false,
    settings: {},
  },
};

function pathOf(input: string | URL | Request): string {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
  return raw.split("?")[0];
}

/** Every request succeeds with the healthy shape for its path. */
export function installHealthyFetch(): void {
  globalThis.fetch = async (input: string | URL | Request) => {
    const body = HEALTHY[pathOf(input)] ?? {};
    return mockResponse(body);
  };
}

/** Every request fails with HTTP 500 (server error, JSON detail). */
export function installFailingFetch(): void {
  globalThis.fetch = async () =>
    mockResponse({ error: "Service unavailable" }, false, 500);
}
