export interface ChatMessage {
  role: string;
  content: string;
  skill?: string;
  // Client-side time the assistant reply arrived (for the answer
  // meta strip). Set by App when the run finishes; never from the
  // server.
  received_at?: string;
  structured?: Record<string, unknown> | null;
  // The tool calls this answer actually made. A sourced answer is one
  // whose actions include a document read/search; an answer with no
  // reading-tool actions is uncited and must look that way.
  actions?: RunAction[];
  // P2: verified citations attached to this answer (excerpt opens on
  // click), IDs the model cited but never retrieved, and whether the
  // answer says the evidence is missing.
  citations?: Citation[];
  citations_invalid?: string[];
  missing_evidence?: boolean;
}

// One tool call the run actually made: its name, its arguments, and
// what came back. Source cards are built from these — never invented.
export interface RunAction {
  tool: string;
  args: Record<string, unknown>;
  result: unknown;
}

// P2: one verified claim-level citation — a passage ID the tools
// returned in that run, resolved to its real excerpt from the store.
export interface Citation {
  passage_id: string;
  doc_id: number;
  title: string;
  excerpt: string;
}

// One chat run: its real stage, its terminal state, and the three
// separate Stop latencies (ms). No progress percentage is ever sent —
// the stage name is all the UI shows.
export interface ChatRun {
  run_id: string;
  conversation_id: string | null;
  status: "queued" | "running" | "done" | "cancelled" | "error";
  stage: string;
  stage_label: string;
  created_at: string;
  stage_at: Record<string, string>;
  result: {
    reply: string | null;
    conversation_id: string;
    actions: RunAction[];
    skill: string;
    structured: Record<string, unknown> | null;
    status: string;
    citations: Citation[];
    citations_invalid: string[];
    missing_evidence: boolean;
  } | null;
  error: string | null;
  actions_count: number;
  stop_ack_ms: number | null;
  worker_free_ms: number | null;
  upstream_closed_ms: number | null;
  stop_reason: string | null;
  stop_calls: number;
}

export interface StopResult {
  ok: boolean;
  run_id: string;
  stopped: boolean;
  reason: string;
  ack_ms: number;
  run: ChatRun;
}

export interface Skill {
  name: string;
  description: string;
  tools: string[];
}

export interface AuditEvent {
  id: number;
  ts: string;
  actor: string;
  kind: string;
  action: string;
  target: string;
  detail: string;
  status: string;
  duration_ms: number;
}

export interface Health {
  status: string;
  model: string;
  ollama_available: boolean;
  ollama_url: string;
  audit_events: number;
  // P0: read-only scheduler status for the UI indicator.
  scheduler_enabled?: boolean;
}

export interface DropInboxItem {
  id: number;
  filename: string;
  size_bytes: number;
  mtime_ns: number;
  sha256: string;
  state: string;
  noticed_at: string;
  created_at: string;
}

export interface DropInboxStatus {
  configured: boolean;
  folder: string;
  folder_set_by: string;
  enabled: boolean;
  supported_types: string[];
  new_count: number;
  exports_dir: string;
}

export interface DropInboxPassage {
  id: string;
  text: string;
}

export interface DraftCheck {
  id: string;
  status: "passed" | "failed" | "pending";
  reason: string;
  description: string;
}

export interface DraftScore {
  score: number;
  passed: number;
  failed: number;
  pending: number;
  blocked: boolean;
  checks: DraftCheck[];
}

export interface DropInboxDraft {
  draft_id: string;
  item_id: number;
  instruction: string;
  job: string;
  source_sha256: string;
  source_filename: string;
  draft: string;
  claims: { text: string; passage: string }[];
  missing: string[];
  conflicts: string[];
  status: string;
  created_at: string;
}

export interface MemoryItem {
  id: number;
  key: string;
  kind: string;
  content: string;
  status: "proposed" | "approved";
  created_at: string;
  updated_at: string;
}

export interface DocumentRow {
  id: number;
  title: string;
  path: string;
  managed: number;
  created_at: string;
  updated_at: string;
  content?: string;
}

export interface DocumentMatch {
  id: number;
  title: string;
  path: string;
  snippet: string;
}

export interface NoteRow {
  id: number;
  title: string;
  body: string;
  tags: string;
  created_at: string;
  updated_at: string;
}


// A saved login as the API returns it: masked only. There is no
// password field on purpose — the server never sends one.
export interface VaultLogin {
  id: number;
  site: string;
  username: string;
  password_masked: string;
  created_at: string;
}

// Lane G — MCP servers, connectors (Gmail first), local API. Tokens
// never appear in any of these shapes: the server returns account +
// status only, and OAuth tokens stay encrypted on disk.
export interface MCPServer {
  name: string;
  transport: string;
  command: string[];
  url: string;
  env_names: string[];
  read_only_tools: string[];
  enabled: boolean;
  added_at: string;
}

export interface MCPTool {
  name: string;
  dot_name: string;
  description: string;
  mutating: boolean;
}

export interface ConnectorEntry {
  name: string;
  label: string;
  capabilities: string[];
  configured: boolean;
  connected: boolean;
  account: string | null;
  status: string;
  setup_steps: string[];
}

export interface GmailMessage {
  id: string;
  subject: string;
  from: string;
  to?: string;
  date: string;
  snippet: string;
  body_text?: string;
}

export interface GmailStatus {
  connector: string;
  configured: boolean;
  connected: boolean;
  account: string | null;
  scopes: string[];
  token_expires_at: number | null;
  setup_steps: string[];
}

export interface LocalWebhook {
  id: number;
  url: string;
  event: string;
  created_at: string;
  last_status: string | null;
  last_delivered_at: string | null;
}

export interface LocalStatus {
  app: string;
  version: string;
  model: string;
  endpoints: Record<string, string>;
  connectors: { name: string; status: string }[];
  mcp_servers: { name: string; enabled: boolean }[];
  webhooks: number;
}

export interface NoteMatch {
  id: number;
  title: string;
  tags: string;
  snippet: string;
}

export interface Owner {
  id: number;
  name: string;
  default_model: string;
  pairing_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface SetupStatus {
  setup_done: boolean;
  owner: Owner | null;
}

export interface ProfileLanguage {
  value: string;
  label: string;
}

export interface Profile {
  setup_done: boolean;
  owner: Owner | null;
  language: string;
  languages: ProfileLanguage[];
  security: {
    desktop_token_set: boolean;
  };
  local_address: string;
  data_dir: string;
  app: string;
}

export interface PairingStatus {
  setup_done: boolean;
  pairing_enabled: boolean;
  code_active: boolean;
  devices: number;
}

export interface PairedDevice {
  id: number;
  name: string;
  created_at: string;
  last_seen_at: string | null;
  revoked: boolean;
}

export interface PairingCode {
  ok: boolean;
  code?: string;
  expires_at?: string;
  pairing_url?: string;
  error?: string;
}

// Voice pane (Lane B): three SEPARATE settings — ASR language,
// reply language, voice. The reply language drives read-aloud
// (utterance language + voice filter); Dot's written replies stay
// exactly as the model writes them.
export interface VoiceSettings {
  asr_language: string;
  reply_language: string;
  voice: string;
}

// Barge-in engine status (voice.py): the decision latency is measured
// on synthetic audio; live_mic is false until a live mic path exists.
export interface VoiceBargeIn {
  available: boolean;
  engine: string;
  state: string;
  live_mic: boolean;
  live_conversation: boolean;
  gate: {
    margin_db: number;
    consecutive_frames: number;
    echo_gain: number;
    min_mic_rms: number;
  };
  latency: {
    decision_audio_ms: number;
    stop_callback_wall_ms: number;
    onset_to_stop_ms: number;
    frames_to_trip: number;
    reps: number;
    median_wall_ms: number;
    p95_wall_ms: number;
    target_ms: number;
    target_met_decision_only: boolean;
    note: string;
  };
  note: string;
}

export interface VoiceLastReply {
  reply: string | null;
  conversation_id: string | null;
}

export const ASR_LANGUAGES = [
  { value: "en-US", label: "English (US)" },
  { value: "en-IN", label: "English (India)" },
  { value: "hi-IN", label: "Hindi" },
  { value: "pa-IN", label: "Punjabi" },
];

export const REPLY_LANGUAGES = [
  { value: "en", label: "English" },
  { value: "hi", label: "Hindi" },
  { value: "hinglish", label: "Hinglish" },
];

// The speechSynthesis utterance language per reply language.
// Hinglish is Hindi in Roman letters — spoken with a hi-IN voice.
export const REPLY_UTTERANCE_LANG: Record<string, string> = {
  en: "en-US",
  hi: "hi-IN",
  hinglish: "hi-IN",
};

// Dot v2 — one approval record (the exact action card). Field names
// match gates._public on the server. `remaining` is client-side only:
// seconds left in the 60-second Undo window, counted down in App.
export interface ApprovalFile {
  path: string;
  size_bytes: number;
  exists: boolean;
}

export interface Approval {
  id: number;
  kind: "change" | "delete";
  tool: string;
  args: Record<string, unknown>;
  what: string;
  why: string;
  files: ApprovalFile[];
  total_bytes: number;
  status:
    | "pending"
    | "awaiting_second"
    | "executed"
    | "rejected"
    | "undone"
    | "expired";
  confirmations: number;
  confirmations_required: number;
  source: string;
  run_id: string | null;
  undo_until: string | null;
  undoable: boolean;
  created_at: string;
  remaining?: number;
}

export interface ApprovalResult {
  ok: boolean;
  approval?: Approval;
  result?: unknown;
  error?: string;
  note?: string;
}

// Dot v2 — one scheduled task (rule 5: creating it IS the one-time
// approval; it then runs silently, zero prompts at run time).
export interface ScheduledTask {
  id: number;
  name: string;
  instruction: string;
  schedule_kind: "daily" | "interval";
  schedule_value: string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  last_status: string | null;
  last_detail: string;
}

// Browser agent (v2 item 6): one multi-step web task in the real
// browser, behind the same approval gates.
export interface BrowserAgentRun {
  id: number;
  task: string;
  driver: string;
  status:
    | "running"
    | "awaiting_approval"
    | "done"
    | "stopped"
    | "failed";
  conversation_id: string | null;
  pending_approval_id: number | null;
  pending_approval?: Approval | null;
  steps: Array<{ turn: number; tool: string; what: string; args: Record<string, unknown> }>;
  summary: string;
  confirmation: string;
  downloads: string[];
  outstanding: string[];
  approvals_granted: number;
  approvals_denied: number;
  started_at: string;
  finished_at: string | null;
  seconds: number;
}

// Dot v2 — Chrome extension status (GET /api/extension/status).
export interface ExtensionStatus {
  ok: boolean;
  connected: boolean;
  backend: string;
  browser_running: boolean;
  browser_url: string | null;
  pending_approvals: number;
}

// Dot v2 — Media Studio (Phase 2): one local creative job. Every
// result is {ok, path?, ...} or {ok: false, error} — a failure is
// data, shown as-is, never a fake success.
export interface MediaResult {
  ok: boolean;
  path?: string;
  preset?: string;
  width?: number;
  height?: number;
  format?: string;
  start_seconds?: number;
  duration_seconds?: number;
  error?: string;
}

// Dot v2 — Skills / Plugins (Phase 2): one installed plugin, one
// refused install, one SkillSpector finding. The score is shown for
// every plugin; a blocked install shows its findings, not silence.
export interface PluginEntry {
  name: string;
  source: string;
  path: string;
  enabled: boolean;
  score: number | null;
  severity: string | null;
  installed_at: string;
}

export interface PluginFinding {
  severity: string | null;
  category: string | null;
  pattern: string | null;
  file: string | null;
  line: number | null;
}

export interface PluginRefusal {
  name: string;
  source: string;
  score: number | null;
  severity: string | null;
  reason: string;
  findings: PluginFinding[];
  at: string;
}

export interface BuiltinPlugin {
  name: string;
  path: string;
  description: string;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!r.ok) throw new Error(`HTTP ${r.status} on ${path}`);
  return r.json() as Promise<T>;
}

export const api = {
  health: () => req<Health>("/api/health"),
  skills: () => req<{ skills: Skill[] }>("/api/skills"),
  // Chat runs (P1): start a run, poll its real stage, stop it.
  // POST /api/chat returns at once with the run — the reply arrives
  // through chatRun() once the run is done.
  chatStart: (message: string, conversation_id?: string | null, skill?: string | null) =>
    req<ChatRun>("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        message,
        conversation_id,
        skill: skill || undefined,
      }),
    }),
  chatRun: (run_id: string) => req<ChatRun>(`/api/chat/runs/${run_id}`),
  chatStop: (run_id: string) =>
    req<StopResult>(`/api/chat/runs/${run_id}/stop`, { method: "POST" }),
  // P2 citations: verified citations saved for one run (survives a
  // restart), and one passage ID resolved to its real excerpt.
  citations: {
    run: (run_id: string) =>
      req<{ run_id: string; citations: Citation[] }>(
        `/api/chat/runs/${run_id}/citations`,
      ),
    get: (passage_id: string) =>
      req<{ citation: Citation }>(
        `/api/citations/${encodeURIComponent(passage_id)}`,
      ),
  },
  audit: (limit = 100) =>
    req<{ events: AuditEvent[]; total: number }>(`/api/audit?limit=${limit}`),
  memory: {
    list: (status?: string) =>
      req<{ memory: MemoryItem[] }>(
        status ? `/api/memory?status=${status}` : "/api/memory",
      ),
    create: (key: string, kind: string, content: string, approved = true) =>
      req<{ ok: boolean; item?: MemoryItem; error?: string }>("/api/memory", {
        method: "POST",
        body: JSON.stringify({ key, kind, content, approved }),
      }),
    approve: (id: number) =>
      req<{ ok: boolean; item?: MemoryItem; error?: string }>(
        `/api/memory/${id}/approve`,
        { method: "POST" },
      ),
    remove: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/memory/${id}`, {
        method: "DELETE",
      }),
  },
  documents: {
    list: (q?: string) =>
      req<{ documents: (DocumentRow | DocumentMatch)[] }>(
        q ? `/api/documents?q=${encodeURIComponent(q)}` : "/api/documents",
      ),
    get: (id: number) =>
      req<{ document: DocumentRow }>(`/api/documents/${id}`),
    create: (title: string, content: string) =>
      req<{ ok: boolean; document?: DocumentRow; error?: string }>(
        "/api/documents",
        { method: "POST", body: JSON.stringify({ title, content }) },
      ),
    register: (title: string, path: string) =>
      req<{ ok: boolean; document?: DocumentRow; error?: string }>(
        "/api/documents",
        { method: "POST", body: JSON.stringify({ title, path }) },
      ),
    remove: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/documents/${id}`, {
        method: "DELETE",
      }),
  },
  notes: {
    list: (q?: string) =>
      req<{ notes: (NoteRow | NoteMatch)[] }>(
        q ? `/api/notes?q=${encodeURIComponent(q)}` : "/api/notes",
      ),
    get: (id: number) => req<{ note: NoteRow }>(`/api/notes/${id}`),
    create: (title: string, body: string, tags: string) =>
      req<{ ok: boolean; note?: NoteRow; error?: string }>("/api/notes", {
        method: "POST",
        body: JSON.stringify({ title, body, tags }),
      }),
    update: (id: number, title: string, body: string, tags: string) =>
      req<{ ok: boolean; note?: NoteRow; error?: string }>(`/api/notes/${id}`, {
        method: "PUT",
        body: JSON.stringify({ title, body, tags }),
      }),
    remove: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/notes/${id}`, {
        method: "DELETE",
      }),
  },
  setup: {
    status: () => req<SetupStatus>("/api/setup/status"),
    createOwner: (name: string, default_model: string) =>
      req<{ ok: boolean; owner?: Owner; error?: string }>("/api/setup/owner", {
        method: "POST",
        body: JSON.stringify({ name, default_model }),
      }),
    updateOwner: (name?: string, default_model?: string) =>
      req<{ ok: boolean; owner?: Owner; error?: string }>("/api/setup/owner", {
        method: "PUT",
        body: JSON.stringify({ name, default_model }),
      }),
  },
  pairing: {
    status: () => req<PairingStatus>("/api/pairing/status"),
    enable: (enabled: boolean) =>
      req<{ ok: boolean; owner?: Owner; error?: string }>(
        "/api/pairing/enable",
        { method: "POST", body: JSON.stringify({ enabled }) },
      ),
    code: () => req<PairingCode>("/api/pairing/code", { method: "POST" }),
    devices: () => req<{ devices: PairedDevice[] }>("/api/pairing/devices"),
    revoke: (id: number) =>
      req<{ ok: boolean; error?: string }>(
        `/api/pairing/devices/${id}/revoke`,
        { method: "POST" },
      ),
  },
  // Profile pane: the owner's own settings, stored on this PC.
  // The token value is never returned — rotate only reports ok.
  profile: {
    get: () => req<Profile>("/api/profile"),
    update: (body: {
      name?: string;
      default_model?: string;
      language?: string;
    }) =>
      req<{ ok: boolean; profile?: Profile; error?: string }>(
        "/api/profile",
        { method: "PUT", body: JSON.stringify(body) },
      ),
    rotateToken: () =>
      req<{ ok: boolean; error?: string }>("/api/profile/rotate-token", {
        method: "POST",
      }),
  },
  // Browser agent: start a run, poll it, give a secret for one
  // run, resume after approval, stop it.
  browserAgent: {
    start: (task: string) =>
      req<BrowserAgentRun>("/api/browser-agent/run", {
        method: "POST",
        body: JSON.stringify({ task }),
      }),
    list: () =>
      req<{ runs: BrowserAgentRun[] }>("/api/browser-agent/runs"),
    get: (id: number) =>
      req<BrowserAgentRun>(`/api/browser-agent/runs/${id}`),
    secret: (id: number, name: string, value: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/browser-agent/runs/${id}/secret`,
        {
          method: "POST",
          body: JSON.stringify({ name, value }),
        },
      ),
    resume: (id: number) =>
      req<BrowserAgentRun>(`/api/browser-agent/runs/${id}/resume`, {
        method: "POST",
        body: JSON.stringify({}),
      }),
    stop: (id: number) =>
      req<{ ok: boolean; run?: BrowserAgentRun; error?: string }>(
        `/api/browser-agent/runs/${id}/stop`,
        { method: "POST" },
      ),
  },
  // Dot v2 approvals: list / approve / reject / undo. Approving a
  // delete the first time only records confirmation 1 — the action
  // runs on the second approval (status "awaiting_second").
  approvals: {
    list: (status?: string) =>
      req<{ approvals: Approval[] }>(
        status ? `/api/approvals?status=${status}` : "/api/approvals",
      ),
    get: (id: number) =>
      req<{ approval: Approval }>(`/api/approvals/${id}`),
    approve: (id: number, credentialAuthorized = false) =>
      req<ApprovalResult>(`/api/approvals/${id}/approve`, {
        method: "POST",
        // P0: the user's explicit credential checkbox. Only ever
        // true when the user ticked it on the card — never from the
        // model. Defaults to false (no body field sent as true).
        body: JSON.stringify({
          credential_authorized: credentialAuthorized,
        }),
      }),
    reject: (id: number) =>
      req<ApprovalResult>(`/api/approvals/${id}/reject`, {
        method: "POST",
      }),
    undo: (id: number) =>
      req<ApprovalResult>(`/api/approvals/${id}/undo`, { method: "POST" }),
  },
  // Dot v2 scheduled tasks (rule 5): creating a task IS the one-time
  // approval — the full definition is shown first, then it runs
  // silently on its schedule with zero prompts.
  tasks: {
    list: () => req<{ tasks: ScheduledTask[] }>("/api/tasks"),
    create: (
      name: string,
      instruction: string,
      schedule_kind: string,
      schedule_value: string,
    ) =>
      req<{ ok: boolean; task?: ScheduledTask; error?: string }>("/api/tasks", {
        method: "POST",
        body: JSON.stringify({ name, instruction, schedule_kind, schedule_value }),
      }),
    update: (
      id: number,
      patch: {
        name?: string;
        instruction?: string;
        schedule_kind?: string;
        schedule_value?: string;
        enabled?: boolean;
      },
    ) =>
      req<{ ok: boolean; task?: ScheduledTask; error?: string }>(
        `/api/tasks/${id}`,
        { method: "PUT", body: JSON.stringify(patch) },
      ),
    remove: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/tasks/${id}`, {
        method: "DELETE",
      }),
    runNow: (id: number) =>
      req<{ ok: boolean; task?: ScheduledTask; result?: unknown; error?: string }>(
        `/api/tasks/${id}/run`,
        { method: "POST" },
      ),
  },
  // Dot v2 Chrome extension: status + one gated action entry point.
  // The extension reads the od_desktop cookie and sends it as the
  // x-ora-dot-token header; actions without approval open a pending
  // approval instead of running.
  extension: {
    status: () => req<ExtensionStatus>("/api/extension/status"),
    action: (tool: string, args: Record<string, unknown> = {}) =>
      req<{ ok: boolean; result?: unknown; error?: string }>(
        "/api/extension/action",
        { method: "POST", body: JSON.stringify({ tool, args }) },
      ),
  },
  // Phase 2 Media Studio: banner / image resize / video trim /
  // vertical 9:16 crop / audio trim. All local, all audited; the
  // banner needs no FFmpeg, the rest do (the backend says so when
  // FFmpeg is missing — the pane shows that error as-is).
  media: {
    banner: (title: string, preset: string, subtitle: string) =>
      req<MediaResult>("/api/media/banner", {
        method: "POST",
        body: JSON.stringify({ title, preset, subtitle }),
      }),
    imageResize: (path: string, width: number, height: number) =>
      req<MediaResult>("/api/media/image/resize", {
        method: "POST",
        body: JSON.stringify({ path, width, height }),
      }),
    videoTrim: (path: string, start_seconds: number, duration_seconds: number) =>
      req<MediaResult>("/api/media/video/trim", {
        method: "POST",
        body: JSON.stringify({ path, start_seconds, duration_seconds }),
      }),
    videoVertical: (path: string) =>
      req<MediaResult>("/api/media/video/vertical", {
        method: "POST",
        body: JSON.stringify({ path }),
      }),
    audioTrim: (
      path: string,
      start_seconds: number,
      duration_seconds: number,
      fade_out_seconds = 0,
    ) =>
      req<MediaResult>("/api/media/audio/trim", {
        method: "POST",
        body: JSON.stringify({ path, start_seconds, duration_seconds, fade_out_seconds }),
      }),
  },
  // Phase 2 Skills / Plugins: list installed + refused, install from
  // a local folder (approved=true IS the explicit user approval —
  // the pane shows the scan result and asks first), enable/disable,
  // and uninstall with two confirmations (v2 delete rule).
  plugins: {
    list: () =>
      req<{ plugins: PluginEntry[]; refused: PluginRefusal[] }>(
        "/api/plugins",
      ),
    builtin: () => req<{ builtin: BuiltinPlugin[] }>("/api/plugins/builtin"),
    install: (path: string, approved: boolean) =>
      req<{
        ok: boolean;
        blocked?: boolean;
        plugin?: PluginEntry;
        score?: number | null;
        severity?: string | null;
        reason?: string;
        findings?: PluginFinding[];
        error?: string;
      }>("/api/plugins/install", {
        method: "POST",
        body: JSON.stringify({ path, approved }),
      }),
    enable: (name: string) =>
      req<{ ok: boolean; plugin?: PluginEntry; error?: string }>(
        `/api/plugins/${encodeURIComponent(name)}/enable`,
        { method: "POST" },
      ),
    disable: (name: string) =>
      req<{ ok: boolean; plugin?: PluginEntry; error?: string }>(
        `/api/plugins/${encodeURIComponent(name)}/disable`,
        { method: "POST" },
      ),
    uninstall: (name: string, confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; removed?: string; error?: string }>(
        `/api/plugins/${encodeURIComponent(name)}`,
        {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again }),
        },
      ),
  },
  dropInbox: {
    status: () => req<DropInboxStatus>("/api/drop-inbox/status"),
    configure: (folder: string) =>
      req<{ ok: boolean; config?: DropInboxStatus; error?: string }>(
        "/api/drop-inbox/configure",
        { method: "POST", body: JSON.stringify({ folder }) },
      ),
    setIntake: (enabled: boolean) =>
      req<{ ok: boolean; config?: DropInboxStatus; error?: string }>(
        "/api/drop-inbox/intake",
        { method: "POST", body: JSON.stringify({ enabled }) },
      ),
    scan: () =>
      req<{ ok: boolean; paused?: boolean; new?: number; items?: DropInboxItem[]; error?: string }>(
        "/api/drop-inbox/scan",
        { method: "POST" },
      ),
    list: (state?: string) =>
      req<{ items: DropInboxItem[] }>(
        state ? `/api/drop-inbox/items?state=${state}` : "/api/drop-inbox/items",
      ),
    read: (id: number) =>
      req<{ ok: boolean; item?: DropInboxItem; passages?: DropInboxPassage[]; error?: string }>(
        `/api/drop-inbox/items/${id}/read`,
        { method: "POST" },
      ),
    draft: (id: number, instruction: string) =>
      req<{ ok: boolean; draft?: DropInboxDraft; score?: DraftScore; error?: string }>(
        `/api/drop-inbox/items/${id}/draft`,
        { method: "POST", body: JSON.stringify({ instruction }) },
      ),
    approve: (id: number) =>
      req<{ ok: boolean; draft_id?: string; reversal_closes_at?: string; error?: string }>(
        `/api/drop-inbox/items/${id}/approve`,
        { method: "POST", body: JSON.stringify({}) },
      ),
    stageExport: (item_id: number, filename: string) =>
      req<{ ok: boolean; export_id?: string; destination?: string; commit_after?: string; reversal_seconds?: number; error?: string }>(
        "/api/drop-inbox/export",
        { method: "POST", body: JSON.stringify({ item_id, filename }) },
      ),
    commitExport: (export_id: string) =>
      req<{ ok: boolean; destination?: string; status?: string; note?: string; error?: string; commit_after?: string }>(
        `/api/drop-inbox/export/${export_id}/commit`,
        { method: "POST" },
      ),
    cancelExport: (export_id: string) =>
      req<{ ok: boolean; status?: string; error?: string }>(
        `/api/drop-inbox/export/${export_id}/cancel`,
        { method: "POST" },
      ),
    dismiss: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/drop-inbox/items/${id}`, {
        method: "DELETE",
      }),
  },
  // Voice pane: three separate settings (ASR language / reply
  // language / voice), the barge-in engine's measured status, and
  // Dot's latest reply for Read aloud. Read-aloud and push-to-talk
  // themselves run on the browser's speech services — there is no
  // backend speak/transcribe endpoint because no TTS/ASR engine
  // runs on the PC yet.
  voice: {
    settings: () => req<{ settings: VoiceSettings }>("/api/voice/settings"),
    updateSettings: (patch: Partial<VoiceSettings>) =>
      req<{ ok: boolean; settings?: VoiceSettings; error?: string }>(
        "/api/voice/settings",
        { method: "PUT", body: JSON.stringify(patch) },
      ),
    bargeIn: () => req<VoiceBargeIn>("/api/voice/barge-in"),
    lastReply: () => req<VoiceLastReply>("/api/voice/last-reply"),
  },
  // Password Vault: saved logins, local only, masked only. Delete is
  // a live delete (v2 rule 4), so it carries both confirmations.
  vault: {
    list: () => req<{ logins: VaultLogin[] }>("/api/vault"),
    create: (site: string, username: string, password: string) =>
      req<{ ok: boolean; login?: VaultLogin; error?: string }>("/api/vault", {
        method: "POST",
        body: JSON.stringify({ site, username, password }),
      }),
    remove: (id: number, confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; error?: string }>(`/api/vault/${id}`, {
        method: "DELETE",
        body: JSON.stringify({ confirm, confirm_again }),
      }),
  },
  // Lane G — MCP servers (14.1): add needs approved=true (the add
  // card shows the server first); remove needs two confirmations.
  mcp: {
    list: () => req<{ servers: MCPServer[] }>("/api/mcp/servers"),
    add: (body: {
      name: string;
      transport: string;
      command?: string[];
      url?: string;
      env_names?: string[];
      read_only_tools?: string[];
      approved: boolean;
    }) =>
      req<{ ok: boolean; server?: MCPServer; error?: string }>(
        "/api/mcp/servers",
        { method: "POST", body: JSON.stringify(body) },
      ),
    enable: (name: string) =>
      req<{ ok: boolean; server?: MCPServer; error?: string }>(
        `/api/mcp/servers/${encodeURIComponent(name)}/enable`,
        { method: "POST" },
      ),
    disable: (name: string) =>
      req<{ ok: boolean; server?: MCPServer; error?: string }>(
        `/api/mcp/servers/${encodeURIComponent(name)}/disable`,
        { method: "POST" },
      ),
    remove: (name: string, confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; removed?: string; error?: string }>(
        `/api/mcp/servers/${encodeURIComponent(name)}`,
        {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again }),
        },
      ),
    tools: (name: string) =>
      req<{ ok: boolean; server?: string; tools?: MCPTool[]; error?: string }>(
        `/api/mcp/servers/${encodeURIComponent(name)}/tools`,
      ),
    callTool: (name: string, tool: string, args: Record<string, unknown>) =>
      req<{ ok: boolean; text?: string; error?: string }>(
        `/api/mcp/servers/${encodeURIComponent(name)}/tools/${encodeURIComponent(tool)}/call`,
        { method: "POST", body: JSON.stringify({ arguments: args }) },
      ),
  },
  // Lane G — Connectors (8.1 Gmail first). Connect opens Google's own
  // sign-in page — Dot never asks for a Google password. A draft or
  // send NEVER executes at once: it opens an approval card, and the
  // response carries needs_approval + approval_id.
  connectors: {
    list: () => req<{ connectors: ConnectorEntry[] }>("/api/connectors"),
    gmailStatus: () => req<GmailStatus>("/api/connectors/gmail/status"),
    gmailConnect: () =>
      req<{ ok: boolean; auth_url?: string; error?: string; setup_steps?: string[] }>(
        "/api/connectors/gmail/connect",
      ),
    gmailDisconnect: (confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; error?: string }>("/api/connectors/gmail/disconnect", {
        method: "POST",
        body: JSON.stringify({ confirm, confirm_again }),
      }),
    gmailSearch: (q: string, max_results = 10) =>
      req<{ ok: boolean; messages?: GmailMessage[]; error?: string }>(
        `/api/connectors/gmail/search?q=${encodeURIComponent(q)}&max_results=${max_results}`,
      ),
    gmailRead: (id: string) =>
      req<{ ok: boolean; message?: GmailMessage; error?: string }>(
        `/api/connectors/gmail/messages/${encodeURIComponent(id)}`,
      ),
    gmailDraft: (to: string, subject: string, body: string) =>
      req<{ ok: boolean; needs_approval?: boolean; approval_id?: number; error?: string }>(
        "/api/connectors/gmail/drafts",
        { method: "POST", body: JSON.stringify({ to, subject, body }) },
      ),
    gmailSend: (to: string, subject: string, body: string) =>
      req<{ ok: boolean; needs_approval?: boolean; approval_id?: number; error?: string }>(
        "/api/connectors/gmail/send",
        { method: "POST", body: JSON.stringify({ to, subject, body }) },
      ),
  },
  // Lane G — Local API (8.12): other apps on this PC, same desktop
  // token as the rest. Webhooks are loopback-only, by design.
  local: {
    status: () => req<LocalStatus>("/api/local/status"),
    webhooks: () => req<{ webhooks: LocalWebhook[] }>("/api/local/webhooks"),
    addWebhook: (url: string) =>
      req<{ ok: boolean; webhook?: LocalWebhook; error?: string }>(
        "/api/local/webhooks",
        { method: "POST", body: JSON.stringify({ url }) },
      ),
    removeWebhook: (id: number, confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; removed?: number; error?: string }>(
        `/api/local/webhooks/${id}`,
        {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again }),
        },
      ),
  },
};
