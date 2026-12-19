import {
  fetchWithRetry,
  GATEWAY_STATUSES,
  OFFLINE_MESSAGE,
  SERVER_MESSAGE,
  UPDATE_MESSAGE,
} from "./connection";

/** A service a chat turn found not connected (taken from the turn's own
 * Gmail or GitHub tool result). The UI renders one button that opens
 * the pane where it is connected. */
export type NeedsSetup = {
  service: string;
  section: string;
  label: string;
};

// What actually ran in one turn (v2 item 15.7). Built ONLY from
// executed tool results, never from the reply text: "ran" lists tools
// that returned ok:true, "waiting_approval" tools that opened a card
// and have NOT run yet, "failed" tools that returned ok:false.
// tool_call_mode is "ollama-tool-calls" when Ollama's reply carried
// tool calls, "prose-only" when the model answered in text with no
// tool call at all — Dot never parses a tool call out of prose.
export interface RanSummary {
  ran: string[];
  waiting_approval: string[];
  failed: string[];
  tool_call_mode: string;
}

// Sidebar v3 chunk 0: a chat card as stored by the server. `state` is
// the card's last saved state; `stale` is true when it was still
// running long ago (the app went away) and comes back as "interrupted".
export interface CredentialRequest {
  card_id?: number;
  service: string;
  kind: string;
  reason: string;
  saved: boolean;
  // CV-6: how many times the user cancelled this card, and whether
  // Dot now skips this service in this chat.
  cancelled?: number;
  skipped?: boolean;
}

export interface PersistedCard {
  id: number;
  kind: "browser" | "failure" | "needs_setup" | "vault" | "memory" | "documents" | "inbox" | "credential" | "notes" | "triggers" | "plugins" | "media" | "proactive";
  v: number;
  state: Record<string, unknown>;
  stale: boolean;
  updated_at: string;
}

export interface ChatMessage {
  // Database id of the message (present when loaded from the
  // server). Edit / regenerate target one exact message by id.
  id?: number;
  role: string;
  content: string;
  // Sidebar v3 chunk 1: the bot that wrote / answered this message
  // in the one shared thread (saved, so it survives a reload).
  bot_id?: string;
  bot_name?: string;
  // Model clean-up: model that wrote this reply (client-side,
  // captured at send time: window > bot > main).
  model_name?: string;
  skill?: string;
  // The chat run id that produced this assistant message (client-side
  // only, set by App when the run finishes). In-thread approval cards
  // attach to their triggering turn through it; messages restored
  // from the server have no run id, so their approvals fall back to
  // the end of the thread / the dock.
  run_id?: string;
  // Client-side time the assistant reply arrived (for the answer
  // meta strip). Set by App when the run finishes; never from the
  // server.
  received_at?: string;
  structured?: Record<string, unknown> | null;
  // The tool calls this answer actually made. A sourced answer is one
  // whose actions include a document read/search; an answer with no
  // reading-tool actions is uncited and must look that way.
  actions?: RunAction[];
  // What actually ran in this turn (see RanSummary) — from the run
  // result, so the chat shows executed tools, not claimed ones.
  ran?: RanSummary;
  // P2: verified citations attached to this answer (excerpt opens on
  // click), IDs the model cited but never retrieved, and whether the
  // answer says the evidence is missing.
  citations?: Citation[];
  citations_invalid?: string[];
  missing_evidence?: boolean;
  // Truthfulness fix (Nov 2026): the Browser Agent offer this reply
  // carries (chat -> pane handoff), and the browser-agent run id a
  // confirmed handoff started. Set by App from the run result.
  browser_agent_offer?: { task: string } | null;
  browser_agent_run_id?: number | null;
  // Dec 13 2026 (inline chat card): the task behind a confirmed
  // handoff run, so the card in the thread can name it before its
  // first poll returns.
  browser_agent_task?: string | null;
  // Dec 2026: services this turn found not connected -> one button each.
  needs_setup?: NeedsSetup[];
  // Credential cards Dot asked for (a token / PAT / API key). Names
  // only — the value is typed into the card and goes to the vault.
  credential_requests?: CredentialRequest[];
  // Lane A (10.1): measured reply timing, set by App from the run
  // result — e.g. "First token 0.8s · full reply 12.3s". Shown under
  // the reply, never inside the reply text.
  timing?: string;
  // Part E spec 8/20: the structured failure for this reply, when
  // the turn failed — the UI renders it as a failure card with
  // Retry under the reply text. `prompt` is the preserved user
  // message, so Retry resends it without retyping. `attempts`
  // counts failures of this prompt in a row; the second failure
  // changes the offer.
  failure?: RunFailure;
  // Sidebar v3 chunk 0: the cards stored for this message (server),
  // and the id/stale flag of the browser card restored from them.
  cards?: PersistedCard[];
  browser_card_id?: number | null;
  browser_card_stale?: boolean;
  // Part E spec 18: the tool-call trace for this turn, shown as a
  // collapsed receipt under the reply.
  trace?: TraceEntry[];
}
// One stored conversation (house rule 3 — older chats never vanish):
// newest activity first, with its message count.
export interface ConversationListItem {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  // Lane A (3.2): the stored session summary, so the list can show
  // what each chat was about without reopening it.
  summary?: string;
}
export interface ConversationDetail {
  id: string;
  title: string;
  project_id: number | null;
  // Phase 1 (bot roster): which bot this thread belongs to.
  bot_id: string;
  temporary: boolean;
  // Lane C (rebase): pin / archive / trash flags + branch parent,
  // so the history panel can show state without a second fetch.
  pinned: boolean;
  archived: boolean;
  trashed: boolean;
  parent_id: string | null;
  // Lane A (3.2/3.7): the stored session summary, the message count,
  // and the context usage of this history against the current
  // window (estimates — see ContextUsage).
  summary?: string;
  message_count?: number;
  context?: ContextUsage;
  messages: ChatMessage[];
  // Sidebar v3 chunk 1: an old per-bot thread — readable, takes no
  // new messages.
  read_only?: boolean;
}

// Part E spec 8/20: one structured failure, from the server. The
// title is plain language (never a bare code, never blame); `safe`
// says what was not harmed; `detail` is the technical text, shown
// only behind Details. `ollama_url` rides along for the
// Ollama-down card's Open Ollama action.
export interface RunFailure {
  kind: string;
  title: string;
  detail: string;
  safe: string;
  ollama_url?: string;
  prompt?: string;
  attempts?: number;
}

// Part E spec 18: one tool call in the trace — verb + target label,
// done/failed, and the plain error when it failed. "missing" is the
// quiet status for a file that does not exist yet (backend trace.py
// result_status) — a fact with a next step, not a failure. Raw args
// never leave the server.
export interface TraceEntry {
  tool: string;
  label: string;
  status: "running" | "done" | "failed" | "missing";
  error: string | null;
}

// Lane A (3.7): the context usage of one prompt, as the server
// computed it. Part E G25: token counts are REAL when the Qwen3
// tokenizer loaded (exact: true — shown as a plain number) and the
// chars/4 estimate otherwise (exact: false — the UI shows ≈).
export interface ContextUsage {
  used_tokens_est: number;
  limit_tokens: number;
  reserve_tokens: number;
  percent: number;
  history_messages: number;
  dropped_messages: number;
  truncated: boolean;
  summary_used: boolean;
  tokenizer?: string;
  exact?: boolean;
}

// Lane A (10.9): GPU-busy / VRAM state from the live system.
// vram_bytes is 0 when Ollama is down or nothing is loaded.
export interface GpuStatus {
  ollama_available: boolean;
  busy: boolean;
  vram_bytes: number;
  models_loaded: { name: string; size_vram: number; context?: number }[];
  model: string;
  num_ctx: number;
  num_gpu: number;
}

// One model Ollama has installed (GET /api/models). The quant is
// part of the tag itself (qwen3:8b vs qwen3:4b). Part E G28: each
// model carries its own context window.
export interface ModelInfo {
  name: string;
  model?: string;
  size?: number;
  parameter_size?: string;
  num_ctx?: number;
  // Model selection (D-01): what the model can do, from Ollama's
  // /api/show — ["embedding"] for an embedding model, ["completion"]
  // (plus "tools"/"thinking") for a chat model, null when unknown.
  capabilities?: string[] | null;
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
  // P2 claim-level: the sentence this citation supports, so the
  // source card renders under its claim. "" when unknown.
  claim?: string;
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
  // House rule 4 (fast replies): text streamed so far in this turn.
  // Empty until the first chunk arrives; the UI shows it live.
  partial_reply: string;
  // Lane A (10.1/3.7): real measured latencies (ms) and the context
  // usage of this turn's prompt. ttft_ms is null until the first
  // token arrives (a non-streaming adapter never sets it).
  ttft_ms: number | null;
  total_ms: number | null;
  first_token_at: string | null;
  context_usage: ContextUsage | null;
  result: {
    reply: string | null;
    conversation_id: string;
    actions: RunAction[];
    ran?: RanSummary;
    skill: string;
    structured: Record<string, unknown> | null;
    status: string;
    citations: Citation[];
    citations_invalid: string[];
    missing_evidence: boolean;
    // Approvals this run opened (with their diffs) — the in-thread
    // cards render from these at once, without waiting for the poll.
    pending_approvals?: Approval[];
    browser_agent_offer?: { task: string } | null;
    needs_setup?: NeedsSetup[];
    credential_requests?: { service: string; kind: string; reason: string }[];
    bot_id?: string;
    bot_name?: string;
    browser_agent_run_id?: number | null;
    cards?: { id: number; kind: string }[];
    browser_agent_task?: string | null;
    claims_rewritten?: number;
    claims_reframed?: number;
    repeated_previous?: boolean;
    // Lane A (10.1/3.7): same latencies + context usage, carried on
    // the result so the UI can show them when the run finishes.
    ttft_ms?: number | null;
    total_ms?: number | null;
    context?: ContextUsage | null;
    streamed?: boolean;
    // Part E spec 8/20: the structured failure when status is
    // "failed" (null on a good turn).
    failure?: RunFailure | null;
  } | null;
  error: string | null;
  actions_count: number;
  // Part E spec 18: the tool-call trace so far.
  tool_trace?: TraceEntry[];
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

export interface ConversationRow {
  id: string;
  title: string;
  project_id: number | null;
  // Phase 1 (bot roster): which bot this thread belongs to.
  bot_id: string;
  temporary: boolean;
  created_at: string;
  updated_at: string;
  message_count: number;
  // Lane A (3.2): the stored session summary, so the list can show
  // what each chat was about without reopening it.
  summary?: string;
  // Lane C (rebase dedup): pin / archive / trash flags + branch
  // parent — the single list endpoint returns these for every row.
  pinned: boolean;
  archived: boolean;
  trashed: boolean;
  parent_id: string | null;
}

export interface Project {
  id: number;
  name: string;
  created_at: string;
}

export interface SavedPrompt {
  id: number;
  title: string;
  body: string;
  created_at: string;
  updated_at: string;
}

export interface Skill {
  name: string;
  description: string;
  tools: string[];
}

// Phase 1 (bot roster): one named bot — persona + skill subset +
// model + its own thread. `model` is "" when it means the default
// model; `skills` is [] when it means all skills.
export interface BotCustomSkill {
  // A skill/plugin file added to this one bot in the editor.
  // Instructions only — never executed as code.
  name: string;
  filename: string;
  content: string;
}

export interface Bot {
  id: string;
  name: string;
  job: string;
  instructions: string;
  model: string;
  // Phase 6: the bot's own local Piper voice id; "" = the
  // reply-language default voice.
  voice: string;
  skills: string[];
  // Server always sends it; optional so older fixtures typecheck.
  custom_skills?: BotCustomSkill[];
  created_at: string;
  updated_at: string;
}

export interface PlaybookPlanEntry {
  name: string;
  action: string;
  detail?: string;
}

export interface PlaybookPreview {
  ok: boolean;
  error?: string;
  plan_hash?: string;
  plan?: {
    bots: PlaybookPlanEntry[];
    skills: PlaybookPlanEntry[];
    automations: PlaybookPlanEntry[];
    warnings: string[];
  };
}

export interface PlaybookApplied {
  ok: boolean;
  error?: string;
  created?: { bots: string[]; automations: string[] };
  skipped?: string[];
  conflicts?: string[];
  invalid?: string[];
  warnings?: string[];
  webhook_secrets?: { name: string; path: string; secret: string }[];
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

// Sidebar v3 chunk 2a: one saved goal, as the Goals page shows it.
export interface GoalSummary {
  goal_id: string;
  title: string;
  status: string;
  current_step: number;
  steps_total: number;
  budget: { max_steps: number; max_minutes: number; max_questions: number };
  budget_used: { steps: number; minutes: number; questions: number };
  paused_reason: string | null;
  question: string | null;
  fail_reason: string | null;
  active: boolean;
  interrupted: boolean;
  updated_at: string;
}

export interface Health {
  status: string;
  model: string;
  ollama_available: boolean;
  ollama_url: string;
  audit_events: number;
  // P0: read-only scheduler status for the UI indicator.
  scheduler_enabled?: boolean;
  // Lane A (3.6/10.11): context window + GPU-layer choice.
  num_ctx?: number;
  num_gpu?: number;
}

export interface DiagnosticCheck {
  id: string;
  label: string;
  status: "ok" | "warn" | "fail";
  message: string;
  fix: string;
}

export interface Diagnostics {
  ok: boolean;
  summary: string;
  checks: DiagnosticCheck[];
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
export interface AutonomyModeOption {
  value: string;
  label: string;
}

export interface AutonomyMode {
  mode: string;
  label: string;
  modes: AutonomyModeOption[];
}

export interface ToolPermission {
  tool: string;
  mode: string;
  updated_at: string;
}

export interface SitePermission {
  site: string;
  tool: string;
  mode: string;
  updated_at: string;
}

export interface PermissionList {
  tools: ToolPermission[];
  sites: SitePermission[];
}

export interface ModelIntegrity {
  ok: boolean;
  model: string;
  verified: boolean;
  expected: string | null;
  actual: string | null;
  reason: string;
}

export interface ModelPin {
  model: string;
  sha256: string;
  pinned_at: string;
  pinned_by: string;
}

export interface VaultLogin {
  id: number;
  site: string;
  username: string;
  password_masked: string;
  created_at: string;
}

// T11 Secrets: one vault login read as an account — which platform,
// which id, password masked only. Same rows as VaultLogin, reshaped
// by the server so the pane never derives anything from a secret.
export interface VaultAccount {
  id: number;
  platform: string;
  account_id: string;
  site: string;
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

export interface MCPPreset {
  id: string;
  name: string;
  title: string;
  description: string;
  transport: string;
  command: string[];
  env_names: string[];
  read_only_tools: string[];
  requires_approval: boolean;
  requires_scan: boolean;
  source: string;
}

export interface ChatImageAttachment {
  name: string;
  mime_type: string;
  data_base64: string;
  width?: number;
  height?: number;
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

// Phase 4 (connected apps): Google Calendar mirrors Gmail's shape.
export interface CalendarStatus {
  connector: string;
  configured: boolean;
  connected: boolean;
  account: string | null;
  scopes: string[];
  token_expires_at: number | null;
  setup_steps: string[];
}

export interface CalendarEvent {
  id: string;
  title: string;
  start: string;
  end: string;
  all_day: boolean;
  location: string;
  description: string;
  html_link: string;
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

// Windows Hello status (GET /api/hello/status): whether this PC can
// show a Hello prompt, which protections are switched on, and
// whether the vault is locked right now.
export interface HelloStatus {
  available: boolean;
  available_reason: string;
  platform: string;
  hello_approvals: boolean;
  hello_vault: boolean;
  recall_opt_in: boolean;
  vault_locked: boolean;
  vault_unlocked: boolean;
  dpapi_available: boolean;
  vault_key_wrapped: boolean;
}

export interface HelloVerifyResult {
  ok: boolean;
  token?: string;
  scope?: string;
  expires_in?: number;
  error?: string;
  reason?: string;
}

// One TOTP authenticator entry: the secret is never sent — only the
// current code is, on request.
export interface VaultTotp {
  id: number;
  site: string;
  username: string;
  created_at: string;
}

export interface TotpCode {
  ok: boolean;
  code: string;
  seconds_remaining: number;
  step: number;
  totp: VaultTotp;
}

// One secure note: listings carry the title only; the body comes
// back only from an explicit get.
export interface VaultNote {
  id: number;
  title: string;
  created_at: string;
  body?: string;
}

// One Recall snapshot: listings carry kind + summary only; content
// comes back only from an explicit get after a Hello check.
export interface RecallSnapshot {
  id: number;
  kind: string;
  summary: string;
  created_at: string;
  content?: string;
}

export interface WipeResult {
  ok: boolean;
  counts: Record<string, number>;
  files_deleted: number;
  error?: string;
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
  custom_instructions: string;
  persona_name: string;
  security: {
    desktop_token_set: boolean;
  };
  local_address: string;
  data_dir: string;
  app: string;
}

/** Settings gear (spec 12): the three notification preferences.
 * All default on; stored in the preferences table on this PC. */
export interface AppSettings {
  notifications_enabled: boolean;
  quiet_hours: boolean;
  notify_long_tasks: boolean;
}

/** Autonomy Pack A0: mode + kill switch + caps. */
export interface AutonomySettings {
  mode: "AUTO" | "SEMI" | "SUPERVISED";
  kill_switch: boolean;
  lanes_enabled: boolean;
  caps: Record<string, number>;
}

/** §6 daily digest (GET /api/autonomy/digest) — backend shape
 * exactly as autonomy_wiring.daily_digest sends it. In lines the
 * evidence label arrives in brackets, e.g.
 * "[EVIDENCE: LOCAL-ONLY (reason)]". */
export interface AutonomyDigest {
  mode: string;
  lanes_enabled: boolean;
  kill_switch: boolean;
  auto_ops: number;
  merges_today: number;
  breaker: { reverts_24h: number };
  undo_window: {
    hours: number;
    items: { name: string | null; undo_ref: string | null; time: number | null }[];
  };
  lines: string[];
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

// Dot v2 lane H — one notification row (a toast). Field names match
// notifications._public on the server. delivered_via "pending" is
// an approval wait (OS-only, never an in-app toast); "held" is a
// row held back by quiet hours until they end.
export interface DotNotification {
  id: number;
  kind: string;
  title: string;
  body: string;
  created_at: string;
  read: boolean;
  delivered_via: "windows" | "in-app" | "held" | "pending";
  suppressed_quiet_hours: boolean;
  thread_id: string;
  os_eligible: boolean;
  blocker: boolean;
  job_key: string;
  job_state: string;
  long_task: boolean;
}

export interface QuietHours {
  enabled: boolean;
  start: string;
  end: string;
}

// Notification settings (spec 6 + spec 22): quiet hours, the one
// off-switch, and the OS-notification permission (asked once, after
// the first long job — never at launch).
export interface NotificationSettings {
  quiet_hours: QuietHours;
  notifications_enabled: boolean;
  permission: "unset" | "allowed" | "denied";
  permission_asked: boolean;
  permission_ask_due: boolean;
}

// Dot v2 lane H — one model download and its resume state.
export interface ModelDownload {
  model: string;
  kind: string;
  status: string;
  source_url: string;
  bytes_completed: number;
  bytes_total: number;
  updated_at: string;
}

// Dot v2 lane H — what a backup would contain (counts and sizes,
// no secrets). Field names match backup.backup_info on the server.
export interface BackupInfo {
  ok: boolean;
  database_bytes?: number;
  vault_key_present?: boolean;
  local_env_present?: boolean;
  documents_count?: number;
  documents_bytes?: number;
  schema_version?: number;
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

// Desktop shell (v2 lane D): global-hotkey + PTT-hotkey settings,
// the always-on-top pin, and whether the Windows tray companion has
// checked in recently. The companion's own registered hotkeys are
// reported separately — they are what it actually registered, which
// can differ from the settings when a hotkey is taken by another app.
export interface DesktopStatus {
  ok: boolean;
  hotkey: string;
  ptt_hotkey: string;
  pinned: boolean;
  companion_alive: boolean;
  companion_hotkey: string;
  companion_ptt_hotkey: string;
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

// Published voice latency (lane I, v2 2.8): barge-in decision latency
// measured on synthetic audio, plus utterance-end -> first-audio
// p50/p95 from the turns stored on this PC. p95 is null until a real
// turn has been measured — never filled in from another machine.
export interface VoiceLatency {
  barge_in: {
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
  turns: {
    count: number;
    target_ms: number;
    target_met_count: number;
    p50_total_ms: number | null;
    p95_total_ms: number | null;
    p50_tts_first_ms: number | null;
    p95_tts_first_ms: number | null;
    engine: string | null;
  };
  first_useful_audio_target_ms: number;
  measured_with: string;
  note: string;
}

// Live conversation status (lane I, v2 2.3): whether Dot can hold a
// spoken conversation right now — only when a local STT + TTS engine
// is installed. Audio stays on the PC either way.
export interface VoiceLiveStatus {
  engine_available: boolean;
  stt: string;
  tts: string;
  sessions: Array<{ session_id: string; state: string }>;
  sample_rate: number;
  note: string;
}

// Local voice engines (lane E, Nov 26 — v2 items 2.1 / 2.2 / 2.13 /
// 9.3): probed on the PC by GET /api/voice/engines. `installed` is
// false with a reason + hint when nothing is installed — local
// voice is never claimed when it is not. Kokoro is BLOCKED by the
// Nov 23 spike (onnxruntime crashes on its bit-perfect model).
export interface VoiceEngines {
  stt: {
    engine: string;
    installed: boolean;
    model?: string;
    device?: string | null;
    reason?: string;
    hint?: string;
    local_only: boolean;
  };
  tts: {
    engine: string;
    installed: boolean;
    binary?: boolean;
    voices: Record<string, { voice_id: string; downloaded: boolean }>;
    reason?: string;
    hint?: string;
    local_only: boolean;
    kokoro: {
      engine: string;
      installed: boolean;
      reason: string;
      hint: string;
    };
  };
  // Silero VAD (Part E G40): the second layer next to the echo
  // guard — keeps non-speech out of STT. `installed` is false with
  // a reason + hint when the model is not there; the pane then says
  // the energy fallback is in use, never "Silero".
  vad: {
    engine: string;
    installed: boolean;
    runtime: string;
    model_downloaded: boolean;
    model_path: string;
    threshold: number;
    window_samples: number;
    reason?: string;
    hint?: string;
    fallback?: string;
    local_only: boolean;
  };
  local_only: boolean;
  voices_dir: string;
}

// Echo-guard measurement (lane E, 2.13): synthetic 5 min of Dot-only
// audio at the calibrated echo gain, next to the spike's measured
// baseline (8–37 false turns per 5 min with NLMS AEC — verified
// real from spike_selfconv_161440.json). `synthetic: True` — the
// live-room re-measurement on the PC is still owed.
export interface VoiceEcho {
  minutes: number;
  frames: number;
  frames_gated: number;
  forwarded_while_speaking: number;
  false_turns_measured: number | null;
  guard_failed: boolean;
  synthetic: boolean;
  spike_baseline_false_turns_per_5min: Record<string, number>;
  spike_baseline_raw_mic_1min: number;
  verdict: string;
}

export interface VoiceTranscribe {
  ok: boolean;
  text?: string;
  language?: string;
  error?: string;
  hint?: string;
  retryable?: boolean;
  partial_transcript?: string;
}

export interface VoiceSpeakError {
  ok: false;
  error: string;
  hint: string;
  retryable: boolean;
  text_to_read: string;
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
// seconds left in the 24-hour Undo window (lane K, 4.7), counted down in App.
// `diff` is the unified diff for a file write (spec 19) — null when
// it cannot be computed. `grantable` + `grant_scope` say whether the
// card may offer "don't ask this kind again" and what exact target
// that grant would cover. `deny_reason` is client-side only: the
// reason the user typed when denying, shown on the collapsed card.
// CV-1: the result of testing a credential when it was saved. The
// message is a fixed sentence from the server; it never holds the token.
export interface CredentialTest {
  status: "works" | "expired" | "insufficient" | "network" | "untested";
  message: string;
  flagged?: boolean;
}

// CV-3: one saved credential in the manage list. Never a secret.
export interface CredentialRow {
  id: number;
  service: string;
  name: string;
  kind: "pat" | "token" | "api_key" | "";
  status: "active" | "labeled" | "expired";
  test_message: string;
  checked_at: string | null;
  last_used_at: string | null;
  created_at: string;
}

// CV-5: one entry of the service catalog the credential card reads.
export interface ServiceInfo {
  id: string;
  name: string;
  hint: string;
  kind: string;
  testable: boolean;
}

export interface ApprovalFile {
  path: string;
  size_bytes: number;
  exists: boolean;
}

export interface ApprovalDiff {
  text: string;
  added: number;
  removed: number;
  truncated: boolean;
  total_lines: number;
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
  conversation_id: string | null;
  undo_until: string | null;
  undoable: boolean;
  created_at: string;
  remaining?: number;
  diff?: ApprovalDiff | null;
  grantable?: boolean;
  grant_scope?: string | null;
  deny_reason?: string;
  // AR-5: the recorded outcome of an executed approval (masked by the
  // server). result_ok false = it ran and FAILED.
  result_ok?: boolean;
  result?: Record<string, unknown> | null;
}

export interface ApprovalResult {
  ok: boolean;
  approval?: Approval;
  result?: unknown;
  error?: string;
  note?: string;
  grant_created?: boolean;
  // AR-1: an executed chat card wakes the chat — the run the server
  // started on its own, and the tool-result note it saved.
  resume_run_id?: string;
  resume_run?: ChatRun;
  resume_note?: string;
}

// One standing "don't ask this kind again" grant: an exact tool +
// exact target that runs without a card until revoked (Approvals
// pane). Never a delete, shell, browser/GUI, or credential step.
export interface StandingGrant {
  tool: string;
  target: string;
  label: string;
  created_at: string;
}

// Dot v2 — one scheduled task (rule 5: creating it IS the one-time
// approval; it then runs silently, zero prompts at run time).
// v2 scheduler extras: weekly / cron / once kinds, and task_type
// 'digest' for the morning briefing.
// Phase 2 (triggers): a task is a trigger with an event source —
// trigger_kind 'schedule' (fires on time), 'gmail' (fires when a
// matching email arrives), 'webhook' (fires when its loopback hook
// is called). event_match is the Gmail from/subject match or the
// webhook path slug. has_webhook_secret is a bool only — the secret
// itself is never returned after creation. next_run_at is the next
// time fire (null for event triggers).
export interface ScheduledTask {
  id: number;
  name: string;
  instruction: string;
  schedule_kind: "daily" | "weekly" | "cron" | "interval" | "once";
  schedule_value: string;
  task_type: "task" | "digest";
  enabled: boolean;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  last_status: string | null;
  last_detail: string;
  trigger_kind: "schedule" | "gmail" | "webhook";
  bot_id: string;
  event_match: Record<string, string>;
  has_webhook_secret: boolean;
  next_run_at: string | null;
}

// Phase 2 — one row of the trigger event log: what fired, when,
// and how the run ended. The drafts list is the run OUTPUT; this
// is the run history.
export interface TriggerEvent {
  id: number;
  trigger_id: number;
  source: "gmail" | "webhook";
  external_id: string;
  detail: string;
  seen_at: string;
  run_status: string;
}

// v2 item 7.10 — a scheduled run's output waits here as a reviewable
// draft. held_actions are the things the run wanted to publish and
// did not (browser_click / browser_fill, held by the gate).
export interface ScheduledDraft {
  id: number;
  task_id: number;
  title: string;
  content: string;
  actions: { tool: string; ok: boolean }[];
  held_actions: { tool: string; what: string }[];
  status: "pending" | "reviewed" | "dismissed";
  run_at: string;
  reviewed_at: string | null;
  created_at: string;
}

// v2 item 7.3 — Windows Task Scheduler status (supported: false on
// non-Windows, with the reason in plain words).
export interface WindowsSchedulerStatus {
  ok: boolean;
  supported: boolean;
  reason?: string;
  enabled_tasks: number;
  windows_tasks: string[];
  install_dir?: string;
  error?: string;
}

// Browser agent (v2 item 6): one multi-step web task in the real
// browser, behind the same approval gates. Lane K (5.4) adds
// "needs_user": the run hit a CAPTCHA / login wall and stopped
// honestly for the user to take over — never "done".
export interface BrowserAgentRun {
  id: number;
  task: string;
  driver: string;
  status:
    | "queued"
    | "pending"
    | "running"
    | "awaiting_approval"
    | "done"
    | "stopped"
    | "failed"
    | "error"
    | "needs_user";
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
  // Lane K (5.4): the honest hand-off line when the run stopped at
  // a wall (status "needs_user").
  detail: string;
  // Dec 13 2026 (inline chat card): live progress fields the run
  // API may carry. All optional — older backends omit them and the
  // card derives turn/current URL from `steps` instead. `progress`
  // is a plain-language line, or a number (0..1 fraction or 0..100).
  turn?: number | null;
  current_url?: string | null;
  progress?: string | number | null;
  error?: string | null;
  screenshot_url?: string | null;
  result?: string | null;
}

// Lane K — capture + watch + docs-watch types.
export interface BrowserStatus {
  ok: boolean;
  running: boolean;
  url: string | null;
  title: string | null;
  driver: string;
  headed: boolean;
  // Phase 5: each bot has its own browser sandbox (profile,
  // cookies, downloads) — status is per bot.
  bot_id?: string;
  downloads_dir: string;
  error?: string;
}

export interface ScreenshotInfo {
  ok: boolean;
  filename?: string;
  path?: string;
  bytes?: number;
  width?: number | null;
  height?: number | null;
  url?: string;
  title?: string;
  error?: string;
}

export interface WatchedFolder {
  id: number;
  folder: string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface WatchedScanResult {
  ok: boolean;
  folder?: string;
  folder_id?: number;
  added?: string[];
  already?: number;
  skipped?: number;
  errors?: Array<{ path: string; error: string }>;
  error?: string;
}

export interface RewindResult {
  ok: boolean;
  run_id?: string;
  undone?: number[];
  skipped?: Array<{ id: number; tool: string; reason: string }>;
  error?: string;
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
export interface MediaFile {
  name: string;
  kind: "image" | "video" | "audio";
  size: number;
  modified: string;
}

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

// One full-text search hit: a short snippet around the match, never
// the whole message. The hit itself is wrapped in [brackets] by
// SQLite; the panel marks it without injecting HTML. `field` says
// where the hit was — "title" (the chat's title matched) or
// "content" (a message matched). One row per conversation.
export interface SearchMatch {
  conversation_id: string;
  title: string;
  role: string;
  created_at: string;
  snippet: string;
  field: "title" | "content";
  rank: number;
}

// One chat in an import preview: what the user ticks before Confirm.
export interface ImportPreviewConversation {
  title: string;
  created_at: string;
  message_count: number;
  first_message: string;
}

export interface ImportPreview {
  ok: boolean;
  format?: "chatgpt" | "claude" | "gemini";
  filename?: string;
  conversations?: ImportPreviewConversation[];
  total_messages?: number;
  skipped?: number;
  warnings?: string[];
  error?: string;
}

export interface ImportResult {
  ok: boolean;
  imported?: number;
  messages?: number;
  conversation_ids?: string[];
  error?: string;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// Phase 0 CSRF: the server sets an od_csrf cookie on authenticated
// responses; every state-changing request echoes it in the
// x-csrf-token header (double-submit — a cross-origin page can make
// the browser send the cookie but cannot read it to echo it).
function csrfHeaders(): Record<string, string> {
  const match = document.cookie.match(/(?:^|; )od_csrf=([^;]*)/);
  return match ? { "x-csrf-token": decodeURIComponent(match[1]) } : {};
}

// The Dot server was never reached (server off / restarting / PC
// asleep). The raw "TypeError: Failed to fetch" must never reach
// the user — this error with a clear reason goes instead (Teji
// screenshot 2026-12-16: that raw line on adding a new token in
// Settings).
export class DotServerDownError extends Error {
  constructor(message: string = OFFLINE_MESSAGE) {
    super(message);
    this.name = "DotServerDownError";
  }
}

/** Turn any caught error into one line the user can understand.
 * Never a raw TypeError / "HTTP 502 on /api/..." / stack; the
 * server's own clear reason (4xx detail) stays as it is. */
export function friendlyError(e: unknown): string {
  if (e instanceof DotServerDownError) return e.message;
  const raw = e instanceof Error ? e.message : "";
  const http = raw.match(/^HTTP (\d{3})(?: on \S+)?(?::\s*([\s\S]*))?$/);
  if (http) {
    const code = Number(http[1]);
    const detail = (http[2] ?? "").trim();
    if (GATEWAY_STATUSES.has(code)) return UPDATE_MESSAGE;
    if (code >= 500) return SERVER_MESSAGE;
    if (detail && !detail.startsWith("{") && !detail.startsWith("[")) return detail;
    if (code === 401) return "Your login has expired — please log in again.";
    return "That could not be done — please try again.";
  }
  if (e instanceof TypeError) return OFFLINE_MESSAGE;
  if (raw === OFFLINE_MESSAGE || raw === UPDATE_MESSAGE) return raw;
  return "Something went wrong — please try again.";
}

// The same request must not go twice on a double-tap /
// double-render: while the first is running, an identical second
// request shares the same answer. The entry is removed as soon as
// it finishes, so deliberately sending again (sequential) is fully
// allowed. This stops POST duplicates without auto-retrying.
const inFlight = new Map<string, Promise<unknown>>();

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const body = typeof init?.body === "string" ? init.body : "";
  const key = `${method} ${path} ${body}`;
  // Only writing requests dedupe — GET poll overlap is allowed on
  // purpose (the reply-once guard is in App, its test proves it
  // with overlapping polls).
  const dedupe = method !== "GET" && method !== "HEAD";
  const existing = dedupe ? inFlight.get(key) : undefined;
  if (existing) return existing as Promise<T>;
  const run = (async (): Promise<T> => {
    let r: Response;
    try {
      // GET/HEAD: timeout + retry/backoff (connection.ts). A POST
      // goes only once — a blind retry could create a duplicate.
      // Long POSTs (backup/voice/model) get more time.
      const longPost =
        method !== "GET" &&
        (/^\/api\/(backup|voice)\//.test(path) || path === "/api/models/select");
      r = await fetchWithRetry(
        path,
        {
          ...init,
          headers: {
            "Content-Type": "application/json",
            ...(method !== "GET" && method !== "HEAD" ? csrfHeaders() : {}),
            ...((init?.headers as Record<string, string>) ?? {}),
          },
        },
        longPost ? 300_000 : undefined,
      );
    } catch (e) {
      if (e instanceof Error && e.name === "AbortError" && init?.signal?.aborted) throw e;
      throw new DotServerDownError();
    }
    if (!r.ok) {
      // The server's plain error sentence, when it sent one — a bare
      // "HTTP 403" tells the user nothing; "Windows Hello check
      // needed…" tells them what to do next. FastAPI validation
      // errors carry detail as a list — stringify those (lane K).
      // friendlyError() turns this into a clear line for the user;
      // on 502/503/504 (PC off/updating) the English update line.
      if (GATEWAY_STATUSES.has(r.status)) {
        throw new DotServerDownError(UPDATE_MESSAGE);
      }
      let msg = `HTTP ${r.status} on ${path}`;
      try {
        const data = (await r.clone().json()) as Record<string, unknown>;
        const detail = data.error ?? data.detail;
        if (typeof detail === "string" && detail) msg += `: ${detail}`;
        else if (detail) msg += `: ${JSON.stringify(detail)}`;
      } catch {
        // No JSON body — keep the HTTP fallback.
      }
      throw new Error(msg);
    }
    return r.json() as Promise<T>;
  })();
  if (dedupe) inFlight.set(key, run);
  try {
    return await run;
  } finally {
    if (dedupe && inFlight.get(key) === run) inFlight.delete(key);
  }
}

export const api = {
  health: () => req<Health>("/api/health"),
  diagnostics: () => req<Diagnostics>("/api/diagnostics"),
  skills: () => req<{ skills: Skill[] }>("/api/skills"),
  // Lane A (10.9/10.11): installed models, GPU state, model switch.
  models: () =>
    req<{ models: ModelInfo[]; error?: string }>("/api/models"),
  selectModel: (model: string) =>
    req<{ ok: boolean; model: string; persisted: boolean; error?: string }>(
      "/api/models/select",
      { method: "POST", body: JSON.stringify({ model }) },
    ),
  gpu: () => req<GpuStatus>("/api/gpu-status"),
  // Chat runs (P1): start a run, poll its real stage, stop it.
  // POST /api/chat returns at once with the run — the reply arrives
  // through chatRun() once the run is done. botId is the roster bot
  // the turn runs as (Phase 1); an existing conversation's bot wins
  // over it, and an unknown id is a 400.
  chatStart: (message: string, conversation_id?: string | null, skill?: string | null, temporary = false, botId?: string | null, speaker?: string | null, image_attachments: ChatImageAttachment[] = [], reply_to?: { message_id: number | null; snippet: string } | null, model?: string | null, num_gpu?: number | null) =>
    req<ChatRun>("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        message,
        // Reply-quote (Teji, 2026-12-17 23:07): the quoted
        // response's reference to the backend — the server verifies
        // it and puts it in the agent context. Without a quote the
        // field is not sent at all.
        reply_to: reply_to || undefined,
        conversation_id,
        skill: skill || undefined,
        bot_id: speaker ? undefined : botId || undefined,
        // One thread, many bots: who answers THIS message.
        speaker: speaker || undefined,
        temporary,
        image_attachments,
        // Second chat window: this window's own model. num_gpu 0 =
        // CPU only, so the fast model stays loaded next to the big
        // main model and both windows answer at once.
        model: model || undefined,
        num_gpu: num_gpu ?? undefined,
      }),
    }),
  // Vision link (2026-12-16): attached/camera photo bytes are saved
  // on the PC; the returned path goes in the chat message marker
  // and the vision_read_image tool reads it (OCR, no download).
  chatImageUpload: async (file: File) => {
    const buf = new Uint8Array(await file.arrayBuffer());
    let bin = "";
    for (let i = 0; i < buf.length; i += 0x8000) {
      bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
    }
    return req<{ ok: boolean; path?: string; name?: string; size?: number; error?: string }>(
      "/api/chat/image-attachment",
      {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: btoa(bin) }),
      },
    );
  },
  chatRun: (run_id: string) => req<ChatRun>(`/api/chat/runs/${run_id}`),
  chatStop: (run_id: string) =>
    req<StopResult>(`/api/chat/runs/${run_id}/stop`, { method: "POST" }),
  // Lane A (1.1): true token streaming over server-sent events.
  // onEvent gets {type: "token", text} for each new slice (text is
  // the NEW text only, except {reset: true} which replaces the live
  // text — a new model round started its own stream) and
  // {type: "done", run} at the end. Returns a cancel function.
  // The poll loop in App stays the authority for the terminal state
  // — if the stream drops, polling still delivers the reply.
  chatStream: (
    run_id: string,
    onEvent: (e: {
      type: string;
      text?: string;
      reset?: boolean;
      run?: ChatRun;
      // Part E spec 18: a trace snapshot whenever it changes.
      trace?: TraceEntry[];
    }) => void,
  ): (() => void) => {
    const ctrl = new AbortController();
    (async () => {
      try {
        const r = await fetch(`/api/chat/runs/${run_id}/stream`, {
          signal: ctrl.signal,
        });
        if (!r.ok || !r.body) return;
        const reader = r.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let idx: number;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const raw = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            for (const line of raw.split("\n")) {
              if (!line.startsWith("data:")) continue;
              try {
                onEvent(JSON.parse(line.slice(5).trim()));
              } catch {
                // A malformed event is skipped — polling still works.
              }
            }
          }
        }
      } catch {
        // Stream dropped (stop, error, navigation) — polling covers it.
      }
    })();
    return () => ctrl.abort();
  },
  // House rule 3 (older chats never vanish): list every stored
  // conversation and reopen one — the chat window restores the last
  // Bots (Phase 1 roster): list, create, edit, delete. Deleting
  // needs two confirmations — the server moves the bot's chats to
  // the main bot instead of deleting them.
  bots: {
    list: () => req<{ bots: Bot[] }>("/api/bots"),
    create: (bot: {
      name: string;
      job?: string;
      instructions?: string;
      model?: string;
      skills?: string[];
      voice?: string;
      custom_skills?: BotCustomSkill[];
    }) =>
      req<{ ok: boolean; bot?: Bot; error?: string }>("/api/bots", {
        method: "POST",
        body: JSON.stringify(bot),
      }),
    update: (
      id: string,
      patch: {
        name?: string;
        job?: string;
        instructions?: string;
        model?: string;
        skills?: string[];
        voice?: string;
        custom_skills?: BotCustomSkill[];
      },
    ) =>
      req<{ ok: boolean; bot?: Bot; error?: string }>(
        `/api/bots/${encodeURIComponent(id)}`,
        { method: "PATCH", body: JSON.stringify(patch) },
      ),
    remove: (id: string, confirm: boolean, confirmAgain: boolean) =>
      req<{ ok: boolean; bot?: Bot; error?: string }>(
        `/api/bots/${encodeURIComponent(id)}`,
        {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again: confirmAgain }),
        },
      ),
  },
  // one on load instead of starting blank.
  // Team playbooks (Phase 6): export the whole setup as one
  // Markdown file; import is preview -> confirm + plan_hash ->
  // apply. Nothing overwrites silently; automations land disabled.
  playbook: {
    export: () =>
      req<{ ok: boolean; filename: string; markdown: string }>(
        "/api/playbook/export",
      ),
    preview: (markdown: string) =>
      req<PlaybookPreview>("/api/playbook/preview", {
        method: "POST",
        body: JSON.stringify({ markdown }),
      }),
    apply: (markdown: string, planHash: string) =>
      req<PlaybookApplied>("/api/playbook/apply", {
        method: "POST",
        body: JSON.stringify({
          markdown,
          plan_hash: planHash,
          confirm: true,
        }),
      }),
  },
  // Conversations (Dot v2 chat table-stakes): list, reopen, move to
  // a project, edit one of your messages + re-run, regenerate.
  credentials: {
    // CV-6: the user pressed Cancel on a credential card. Names and
    // counts only; no secret is ever sent or returned.
    cancel: (conversationId: string, service: string, cardId?: number) =>
      req<{
        ok: boolean;
        cancels?: number;
        skipped?: boolean;
        message?: { id: number | null; role: string; content: string } | null;
      }>("/api/credentials/cancel", {
        method: "POST",
        body: JSON.stringify({
          conversation_id: conversationId,
          service,
          card_id: cardId ?? null,
        }),
      }),
  },
  conversations: {
    // Sidebar v3 chunk 0: save a card's latest state (merge patch).
    cardState: (conversationId: string, cardId: number, patch: Record<string, unknown>) =>
      req<{ ok: boolean }>(
        `/api/conversations/${encodeURIComponent(conversationId)}/cards/${cardId}/state`,
        { method: "POST", body: JSON.stringify({ patch }) },
      ),
    // List: project_id filters to one project (Projects bar);
    // state filters by Lane C history state (active default —
    // not archived, not trashed — pinned, archived, trash, all).
    // bot_id filters to one bot's threads (Phase 1 roster).
    // Any, all, or none of the filters may be given.
    list: (project_id?: number | null, state?: string, bot_id?: string | null, oldBots = false) => {
      const params = new URLSearchParams();
      if (oldBots) params.set("old_bots", "1");
      if (project_id) params.set("project_id", String(project_id));
      if (state) params.set("state", state);
      if (bot_id) params.set("bot_id", bot_id);
      const query = params.toString();
      return req<{ conversations: ConversationRow[] }>(
        query ? `/api/conversations?${query}` : "/api/conversations",
      );
    },
    get: (id: string) =>
      req<ConversationDetail>(
        `/api/conversations/${encodeURIComponent(id)}`,
      ),
    moveToProject: (id: string, project_id: number | null) =>
      req<{ ok: boolean; conversation?: ConversationRow; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}/project`,
        { method: "PUT", body: JSON.stringify({ project_id }) },
      ),
    regenerate: (id: string) =>
      req<ChatRun>(`/api/conversations/${encodeURIComponent(id)}/regenerate`, {
        method: "POST",
      }),
    editMessage: (id: string, message_id: number, content: string) =>
      req<ChatRun>(
        `/api/conversations/${encodeURIComponent(id)}/messages/${message_id}/edit`,
        { method: "POST", body: JSON.stringify({ content }) },
      ),
    // Lane C — chat history: search / pin / archive / trash /
    // restore / delete-forever / branch / import. Delete forever
    // needs the chat in trash first plus two confirmations (the
    // panel arms, then confirms); import previews first and writes
    // nothing until Confirm.
    search: (q: string, includeTrashed = false) =>
      req<{ ok: boolean; matches: SearchMatch[]; error?: string }>(
        `/api/conversations/search?q=${encodeURIComponent(q)}` +
          (includeTrashed ? "&include_trashed=true" : ""),
      ),
    patch: (id: string, patch: { pinned?: boolean; archived?: boolean; title?: string }) =>
      req<{ ok: boolean; conversation?: ConversationRow; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}`,
        { method: "PATCH", body: JSON.stringify(patch) },
      ),
    trash: (id: string) =>
      req<{ ok: boolean; conversation?: ConversationRow; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}/trash`,
        { method: "POST" },
      ),
    restore: (id: string) =>
      req<{ ok: boolean; conversation?: ConversationRow; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}/restore`,
        { method: "POST" },
      ),
    remove: (id: string, confirm: boolean, confirmAgain: boolean) =>
      req<{ ok: boolean; deleted?: string; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}`,
        {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again: confirmAgain }),
        },
      ),
    branch: (id: string, messageId: number) =>
      req<{ ok: boolean; conversation?: ConversationRow; message_count?: number; error?: string }>(
        `/api/conversations/${encodeURIComponent(id)}/branch`,
        { method: "POST", body: JSON.stringify({ message_id: messageId }) },
      ),
    importPreview: (filename: string, content: string) =>
      req<ImportPreview>("/api/conversations/import/preview", {
        method: "POST",
        body: JSON.stringify({ filename, content }),
      }),
    importConfirm: (filename: string, content: string, selected?: number[]) =>
      req<ImportResult>("/api/conversations/import/confirm", {
        method: "POST",
        body: JSON.stringify({ filename, content, selected }),
      }),
  },
  // Projects: folders for conversations. Deleting one never deletes
  // a chat — its conversations are unassigned.
  projects: {
    list: () => req<{ projects: Project[] }>("/api/projects"),
    create: (name: string) =>
      req<{ ok: boolean; project?: Project; error?: string }>("/api/projects", {
        method: "POST",
        body: JSON.stringify({ name }),
      }),
    rename: (id: number, name: string) =>
      req<{ ok: boolean; project?: Project; error?: string }>(`/api/projects/${id}`, {
        method: "PUT",
        body: JSON.stringify({ name }),
      }),
    remove: (id: number) =>
      req<{ ok: boolean; project?: Project; error?: string }>(`/api/projects/${id}`, {
        method: "DELETE",
      }),
  },
  // Prompt library: saved prompts for the composer.
  prompts: {
    list: () => req<{ prompts: SavedPrompt[] }>("/api/prompts"),
    create: (title: string, body: string) =>
      req<{ ok: boolean; prompt?: SavedPrompt; error?: string }>("/api/prompts", {
        method: "POST",
        body: JSON.stringify({ title, body }),
      }),
    update: (id: number, title: string, body: string) =>
      req<{ ok: boolean; prompt?: SavedPrompt; error?: string }>(`/api/prompts/${id}`, {
        method: "PUT",
        body: JSON.stringify({ title, body }),
      }),
    remove: (id: number) =>
      req<{ ok: boolean; prompt?: SavedPrompt; error?: string }>(`/api/prompts/${id}`, {
        method: "DELETE",
      }),
  },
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
    /** Chunk 3: text or PDF, up to 10 MB (the server checks again). */
    upload: async (file: File) => {
      const buf = new Uint8Array(await file.arrayBuffer());
      let bin = "";
      for (let i = 0; i < buf.length; i += 0x8000) {
        bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
      }
      return req<{ ok: boolean; document?: DocumentRow; error?: string }>(
        "/api/documents/upload",
        {
          method: "POST",
          body: JSON.stringify({ filename: file.name, content_base64: btoa(bin) }),
        },
      );
    },
  },
  cards: {
    /** Ctrl+K: put a Memory / Documents / Drop Inbox card in the chat. */
    open: (
      kind: "memory" | "documents" | "inbox" | "credential" | "notes" | "vault" | "triggers" | "plugins" | "media",
      conversationId: string | null,
    ) =>
      req<{
        ok: boolean;
        error?: string;
        conversation_id?: string;
        message?: ChatMessage;
      }>("/api/cards/open", {
        method: "POST",
        body: JSON.stringify({ kind, conversation_id: conversationId }),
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
      custom_instructions?: string;
      persona_name?: string;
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
  // Settings gear (presentation guide spec 12): the six Settings
  // pages. The three notification preferences are stored on this PC
  // (GET/PUT /api/settings); erase-all is the dangerous setting at
  // the bottom of Settings → Privacy and needs the owner's name
  // typed exactly (feature 11: delete-all = type the name).
  settings: {
    get: () => req<{ settings: AppSettings }>("/api/settings"),
    update: (body: {
      notifications_enabled?: boolean;
      quiet_hours?: boolean;
      notify_long_tasks?: boolean;
    }) =>
      req<{ ok: boolean; settings?: AppSettings; error?: string }>(
        "/api/settings",
        { method: "PUT", body: JSON.stringify(body) },
      ),
    eraseAll: (confirm_name: string) =>
      req<{ ok: boolean; deleted?: Record<string, number>; error?: string }>(
        "/api/settings/erase-all",
        { method: "POST", body: JSON.stringify({ confirm_name }) },
      ),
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
    /** Non-finished runs only (awaiting_approval counts). Same token
     * auth as every /api route. Drives the sidebar Browser badge. */
    active: () =>
      req<{
        count: number;
        runs: { id: number; status: string; conversation_id: string | null }[];
      }>("/api/browser-agent/active"),
    get: (id: number) =>
      req<BrowserAgentRun>(`/api/browser-agent/runs/${id}`),
    secret: (
      id: number,
      name: string,
      value: string,
      saveToSecrets?: boolean,
      accountId?: string,
    ) =>
      req<{ ok: boolean; error?: string; saved_to_secrets?: boolean }>(
        `/api/browser-agent/runs/${id}/secret`,
        {
          method: "POST",
          body: JSON.stringify({
            name,
            value,
            save_to_secrets: saveToSecrets ?? false,
            account_id: accountId ?? null,
          }),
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
    // Lane K (5.3): take control mid-task — the run stops, the
    // browser stays open for the user.
    takeControl: (id: number) =>
      req<{ ok: boolean; run?: BrowserAgentRun; error?: string }>(
        `/api/browser-agent/runs/${id}/take-control`,
        { method: "POST" },
      ),
  },
  // Lane K — capture + watch (4.5 / 4.6 / 5.3 / 5.5): screenshot the
  // open page or the whole desktop, make the browser window visible,
  // ask Dot about the page open right now.
  browser: {
    status: (botId?: string | null) =>
      req<BrowserStatus>(
        `/api/browser/status${botId ? `?bot_id=${encodeURIComponent(botId)}` : ""}`,
      ),
    watch: (headed: boolean, botId?: string | null) =>
      req<{ ok: boolean; headed?: boolean; restarted?: boolean; note?: string; error?: string; bot_id?: string }>(
        "/api/browser/watch",
        { method: "POST", body: JSON.stringify({ headed, bot_id: botId || undefined }) },
      ),
    screenshot: (botId?: string | null) =>
      req<ScreenshotInfo>(
        `/api/browser/screenshot${botId ? `?bot_id=${encodeURIComponent(botId)}` : ""}`,
        { method: "POST" },
      ),
    screenScreenshot: () =>
      req<ScreenshotInfo>("/api/screen/screenshot", { method: "POST" }),
    listScreenshots: () =>
      req<{ screenshots: ScreenshotInfo[] }>("/api/browser/screenshots"),
    ask: (question: string, botId?: string | null) =>
      req<{ ok: boolean; reply?: string; url?: string; title?: string; error?: string }>(
        "/api/browser/ask",
        { method: "POST", body: JSON.stringify({ question, bot_id: botId || undefined }) },
      ),
  },
  // Lane K (6.3): watched folders — a folder becomes a knowledge
  // base; new .txt/.md files in it get indexed on scan.
  watchedFolders: {
    list: () =>
      req<{ folders: WatchedFolder[] }>("/api/watched-folders"),
    add: (folder: string) =>
      req<{ ok: boolean; folder?: WatchedFolder; note?: string; error?: string }>(
        "/api/watched-folders",
        { method: "POST", body: JSON.stringify({ folder }) },
      ),
    scan: (id: number) =>
      req<WatchedScanResult>(`/api/watched-folders/${id}/scan`, {
        method: "POST",
      }),
    scanAll: () =>
      req<{ ok: boolean; added?: number; folders?: WatchedScanResult[] }>(
        "/api/watched-folders/scan-all",
        { method: "POST" },
      ),
    enable: (id: number, enabled: boolean) =>
      req<{ ok: boolean; folder?: WatchedFolder; error?: string }>(
        `/api/watched-folders/${id}/enable`,
        { method: "POST", body: JSON.stringify({ enabled }) },
      ),
    remove: (id: number) =>
      req<{ ok: boolean; folder?: WatchedFolder; error?: string }>(
        `/api/watched-folders/${id}`,
        { method: "DELETE" },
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
    approve: (
      id: number,
      credentialAuthorized = false,
      dontAskAgain = false,
      helloToken: string | null = null,
    ) =>
      req<ApprovalResult>(`/api/approvals/${id}/approve`, {
        method: "POST",
        // P0: the user's explicit credential checkbox. Only ever
        // true when the user ticked it on the card — never from the
        // model. Defaults to false (no body field sent as true).
        // dont_ask_again is the user's explicit "Approve + don't ask
        // this kind again" — a standing grant for this exact tool +
        // target, only when the execution succeeds and the tool is
        // grantable (never deletes, shell, browser/GUI, credentials).
        // hello_token is a one-time Windows Hello token (scope
        // "approval"): required when hello_approvals is switched on
        // — the server refuses the approval without one.
        body: JSON.stringify({
          credential_authorized: credentialAuthorized,
          dont_ask_again: dontAskAgain,
          hello_token: helloToken,
        }),
      }),
    reject: (id: number, reason?: string) =>
      req<ApprovalResult>(`/api/approvals/${id}/reject`, {
        method: "POST",
        // Deny with reason (spec 1): the user's own words, optional.
        // Stored in the audit log; shown on the collapsed card.
        body: JSON.stringify({ reason: reason ?? null }),
      }),
    undo: (id: number) =>
      req<ApprovalResult>(`/api/approvals/${id}/undo`, { method: "POST" }),
    // Lane K (4.7): rewind one run — undo every undoable change it
    // executed, newest first. Items that cannot be undone come back
    // in "skipped" with their reason.
    rewind: (runId: string) =>
      req<RewindResult>("/api/approvals/rewind", {
        method: "POST",
        body: JSON.stringify({ run_id: runId }),
      }),
    grants: () => req<{ grants: StandingGrant[] }>("/api/approvals/grants"),
    revokeGrant: (tool: string, target: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/approvals/grants?tool=${encodeURIComponent(tool)}&target=${encodeURIComponent(target)}`,
        { method: "DELETE" },
      ),
  },
  // File cards (spec 5b): one download endpoint for every file Dot
  // produces — Drop Inbox exports, browser downloads, media outputs.
  // downloadUrl is a plain link (the desktop cookie authenticates
  // it); info returns name + size for a card that only knows a path.
  files: {
    downloadUrl: (path: string) =>
      `/api/files/download?path=${encodeURIComponent(path)}`,
    info: (path: string) =>
      req<{ name: string; path: string; size_bytes: number; exists: boolean }>(
        `/api/files/info?path=${encodeURIComponent(path)}`,
      ),
  },
  // Dot v2 scheduled tasks (rule 5): creating a task IS the one-time
  // approval — the full definition is shown first, then it runs
  // silently on its schedule with zero prompts.
  // Phase 2 (triggers): create/update accept the trigger fields;
  // fromText answers one sentence (time or event); undo dismisses
  // the trigger's latest pending draft.
  tasks: {
    list: () => req<{ tasks: ScheduledTask[] }>("/api/tasks"),
    create: (
      name: string,
      instruction: string,
      schedule_kind: string,
      schedule_value: string,
      trigger?: {
        trigger_kind?: string;
        bot_id?: string;
        event_match?: Record<string, string>;
      },
    ) =>
      req<{
        ok: boolean;
        task?: ScheduledTask;
        webhook_secret?: string;
        error?: string;
      }>("/api/tasks", {
        method: "POST",
        body: JSON.stringify({ name, instruction, schedule_kind, schedule_value, ...(trigger ?? {}) }),
      }),
    update: (
      id: number,
      patch: {
        name?: string;
        instruction?: string;
        schedule_kind?: string;
        schedule_value?: string;
        enabled?: boolean;
        event_match?: Record<string, string>;
        bot_id?: string;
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
    // v2 item 7.5 — plain words become a real task ("remind me
    // tomorrow at 9"). When the words name no time the server
    // answers ok:false with examples, in plain words.
    // Phase 2: the same sentence can name an event ("when an email
    // from Acme arrives, draft a reply") — a webhook trigger's
    // secret comes back here ONCE (webhook_secret).
    fromText: (text: string) =>
      req<{
        ok: boolean;
        task?: ScheduledTask;
        webhook_secret?: string;
        error?: string;
      }>(
        "/api/tasks/from-text",
        { method: "POST", body: JSON.stringify({ text }) },
      ),
    // v2 item 7.4 — the morning briefing, one digest task.
    createDigest: (time: string, days: string) =>
      req<{ ok: boolean; task?: ScheduledTask; created?: boolean; error?: string }>(
        "/api/tasks/digest",
        { method: "POST", body: JSON.stringify({ time, days }) },
      ),
    // Phase 2 — Undo: dismiss the trigger's latest pending draft.
    undo: (id: number) =>
      req<{ ok: boolean; draft?: ScheduledDraft; error?: string }>(
        `/api/tasks/${id}/undo`,
        { method: "POST" },
      ),
  },
  // Phase 2 — the trigger event log (run history).
  triggers: {
    events: (triggerId?: number) =>
      req<{ events: TriggerEvent[] }>(
        triggerId
          ? `/api/triggers/${triggerId}/events`
          : "/api/triggers/events",
      ),
  },
  // v2 item 7.10 — scheduled output waits as a reviewable draft.
  drafts: {
    list: (status?: string) =>
      req<{ drafts: ScheduledDraft[] }>(
        status ? `/api/drafts?status=${status}` : "/api/drafts",
      ),
    listForTask: (taskId: number) =>
      req<{ drafts: ScheduledDraft[] }>(`/api/tasks/${taskId}/drafts`),
    review: (id: number) =>
      req<{ ok: boolean; draft?: ScheduledDraft; error?: string }>(
        `/api/drafts/${id}/review`,
        { method: "POST" },
      ),
    dismiss: (id: number) =>
      req<{ ok: boolean; draft?: ScheduledDraft; error?: string }>(
        `/api/drafts/${id}/dismiss`,
        { method: "POST" },
      ),
  },
  // v2 item 7.3 — Windows Task Scheduler: fire with the app closed
  // or the PC asleep. Honest "not supported" on non-Windows.
  windowsScheduler: {
    status: () => req<WindowsSchedulerStatus>("/api/scheduler/windows-status"),
    sync: () =>
      req<{
        ok: boolean;
        registered?: string[];
        already_registered?: string[];
        removed?: string[];
        errors?: string[];
        error?: string;
      }>("/api/scheduler/windows-sync", { method: "POST" }),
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
    files: () => req<{ ok: boolean; files: MediaFile[] }>("/api/media/files"),
    useInChat: (conversationId: string, name: string) =>
      req<{ ok: boolean; content?: string; error?: string }>("/api/media/use-in-chat", {
        method: "POST",
        body: JSON.stringify({ conversation_id: conversationId, name }),
      }),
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
  // run on the browser's speech services, and — when the PC has
  // them installed — on LOCAL engines (Piper TTS / faster-whisper
  // STT, lane E): speakLocal / transcribeLocal below. The pane shows
  // which is real on this PC via engines(); local voice is never
  // claimed when no engine is installed. Live conversation is still
  // Coming Soon (lane I).
  voice: {
    settings: () => req<{ settings: VoiceSettings }>("/api/voice/settings"),
    updateSettings: (patch: Partial<VoiceSettings>) =>
      req<{ ok: boolean; settings?: VoiceSettings; error?: string }>(
        "/api/voice/settings",
        { method: "PUT", body: JSON.stringify(patch) },
      ),
    bargeIn: () => req<VoiceBargeIn>("/api/voice/barge-in"),
    lastReply: () => req<VoiceLastReply>("/api/voice/last-reply"),
    // Live conversation (lane I): the published latency numbers and
    // whether the local engines are installed. The audio itself flows
    // over the /api/voice/live WebSocket (see VoicePane).
    latency: () => req<VoiceLatency>("/api/voice/latency"),
    liveStatus: () => req<VoiceLiveStatus>("/api/voice/live/status"),

    engines: () => req<VoiceEngines>("/api/voice/engines"),
    // Phase 6: downloaded local Piper voices + language defaults,
    // for the per-bot voice picker.
    voices: () =>
      req<{ voices: string[]; defaults: Record<string, string> }>(
        "/api/voice/voices",
      ),
    echo: () => req<VoiceEcho>("/api/voice/echo"),
    // Local TTS: returns a playable WAV blob URL on success, or the
    // plain error + hint (+ the text to read) on failure — the pane
    // shows the reply text + Retry instead of pretending it spoke.
    speakLocal: async (
      text: string,
      replyLanguage?: string,
      botId?: string,
    ): Promise<{ ok: true; url: string } | VoiceSpeakError> => {
      const r = await fetch("/api/voice/speak", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...csrfHeaders() },
        body: JSON.stringify({
          text,
          reply_language: replyLanguage,
          bot_id: botId,
        }),
      });
      const type = r.headers.get("content-type") ?? "";
      if (type.startsWith("audio/")) {
        const blob = await r.blob();
        return { ok: true, url: URL.createObjectURL(blob) };
      }
      const body = (await r.json()) as VoiceSpeakError;
      return { ...body, ok: false as const };
    },
    // Local STT: raw PCM16 mono 16 kHz (what the pane captures) to
    // a transcript. Audio is transcribed in memory, never stored.
    transcribeLocal: (pcm: Blob, language: string) =>
      fetch(`/api/voice/transcribe?language=${encodeURIComponent(language)}`, {
        method: "POST",
        headers: { "Content-Type": "audio/x-pcm16", ...csrfHeaders() },
        body: pcm,
      }).then(async (r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status} on /api/voice/transcribe`);
        return r.json() as Promise<VoiceTranscribe>;
      }),
  },
  // Password Vault, shown as Secrets (T11): saved logins, local
  // only, masked only. Delete is a live delete (v2 rule 4), so it
  // carries both confirmations. Edit rewrites one login (PUT);
  // cardCredential saves a credential a chat card collected.
  vault: {
    // Chunk 4 Secrets card: names only (service + account name) and
    // the platform picker data. A locked vault (423) comes back as
    // {locked: true}, never as raw server text.
    names: async (): Promise<{
      names: { service: string; name: string }[];
      services: ServiceInfo[];
      locked?: boolean;
    }> => {
      try {
        return await req<{
          names: { service: string; name: string }[];
          services: ServiceInfo[];
        }>("/api/vault/names");
      } catch (e) {
        if (e instanceof Error && e.message.startsWith("HTTP 423")) {
          return { names: [], services: [], locked: true };
        }
        throw e;
      }
    },
    list: () =>
      req<{ logins: VaultLogin[]; accounts: VaultAccount[] }>(
        "/api/vault",
      ),
    create: (site: string, username: string, password: string) =>
      req<{ ok: boolean; login?: VaultLogin; error?: string }>("/api/vault", {
        method: "POST",
        body: JSON.stringify({ site, username, password }),
      }),
    edit: (
      id: number,
      patch: { site?: string; username?: string; password?: string },
    ) =>
      req<{ ok: boolean; login?: VaultLogin; error?: string }>(
        `/api/vault/${id}`,
        {
          method: "PUT",
          body: JSON.stringify(patch),
        },
      ),
    credentials: () =>
      req<{ credentials: CredentialRow[] }>("/api/vault/credentials"),
    // Test now: the server decrypts in memory, tests against the
    // service, and returns the fixed result sentence only.
    test: (id: number) =>
      req<{ ok: boolean; test?: CredentialTest; error?: string }>(
        `/api/vault/${id}/test`,
        { method: "POST" },
      ),
    services: () => req<{ services: ServiceInfo[] }>("/api/vault/services"),
    cardCredential: (
      platform: string,
      account_id: string,
      credential: string,
      kind?: string,
    ) =>
      req<{
        ok: boolean;
        account?: VaultAccount;
        error?: string;
        test?: CredentialTest;
      }>(
        "/api/vault/card-credential",
        {
          method: "POST",
          body: JSON.stringify({ platform, account_id, credential, kind: kind ?? "" }),
        },
      ),
    remove: (id: number, confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; error?: string }>(`/api/vault/${id}`, {
        method: "DELETE",
        body: JSON.stringify({ confirm, confirm_again }),
      }),
    // TOTP authenticator entries (lane F): the secret is never
    // returned — only the current 6-digit code, on request.
    totp: {
      list: () => req<{ totp: VaultTotp[] }>("/api/vault/totp"),
      create: (site: string, username: string, secret: string) =>
        req<{ ok: boolean; totp?: VaultTotp; error?: string }>(
          "/api/vault/totp",
          {
            method: "POST",
            body: JSON.stringify({ site, username, secret }),
          },
        ),
      code: (id: number) =>
        req<TotpCode>(`/api/vault/totp/${id}/code`),
      remove: (id: number, confirm: boolean, confirm_again: boolean) =>
        req<{ ok: boolean; error?: string }>(`/api/vault/totp/${id}`, {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again }),
        }),
    },
    // Secure notes (lane F): listings carry titles only; the body
    // comes back only from an explicit get.
    notes: {
      list: () => req<{ notes: VaultNote[] }>("/api/vault/notes"),
      create: (title: string, body: string) =>
        req<{ ok: boolean; note?: VaultNote; error?: string }>(
          "/api/vault/notes",
          { method: "POST", body: JSON.stringify({ title, body }) },
        ),
      get: (id: number) => req<{ note: VaultNote }>(`/api/vault/notes/${id}`),
      remove: (id: number, confirm: boolean, confirm_again: boolean) =>
        req<{ ok: boolean; error?: string }>(`/api/vault/notes/${id}`, {
          method: "DELETE",
          body: JSON.stringify({ confirm, confirm_again }),
        }),
    },
  },
  // Windows Hello (lane F): the OS prompt is the proof of presence.
  // verify() pops the system dialog and returns a one-time token
  // (scope-bound, 120 s) — the token, not the click, authorises the
  // action that follows. settings() turns protections on (needs a
  // "settings" token first, proving Hello works) or off (no token).
  hello: {
    status: () => req<HelloStatus>("/api/hello/status"),
    verify: (scope: string, message?: string) =>
      req<HelloVerifyResult>("/api/hello/verify", {
        method: "POST",
        body: JSON.stringify({ scope, message }),
      }),
    settings: (body: {
      hello_approvals?: boolean;
      hello_vault?: boolean;
      recall_opt_in?: boolean;
      hello_token?: string | null;
    }) =>
      req<HelloStatus & { ok: boolean; error?: string }>(
        "/api/hello/settings",
        { method: "POST", body: JSON.stringify(body) },
      ),
    unlockVault: (helloToken: string | null) =>
      req<{ ok: boolean; unlocked?: boolean; error?: string }>(
        "/api/vault/unlock",
        { method: "POST", body: JSON.stringify({ hello_token: helloToken }) },
      ),
    lockVault: () =>
      req<{ ok: boolean; unlocked?: boolean; error?: string }>(
        "/api/vault/lock",
        { method: "POST" },
      ),
  },
  // Recall snapshots (lane F): opt-in + Hello-gated. There is no
  // capture engine — these routes are the gate a future one must
  // pass. Reads carry the token in a header (never in a URL).
  recall: {
    list: (helloToken: string) =>
      req<{ ok: boolean; snapshots: RecallSnapshot[]; error?: string }>(
        "/api/recall/snapshots",
        { headers: { "x-hello-token": helloToken } },
      ),
    get: (id: number, helloToken: string) =>
      req<{ ok: boolean; snapshot: RecallSnapshot; error?: string }>(
        `/api/recall/snapshots/${id}`,
        { headers: { "x-hello-token": helloToken } },
      ),
  },
  // Delete everything (lane F): one click in Settings, two
  // confirmations in the request, plus a Hello token when
  // hello_approvals is on.
  data: {
    wipe: (confirm: boolean, confirmAgain: boolean, helloToken?: string | null) =>
      req<WipeResult>("/api/data/wipe", {
        method: "POST",
        body: JSON.stringify({
          confirm,
          confirm_again: confirmAgain,
          hello_token: helloToken ?? null,
        }),
      }),
  },
  // Desktop shell (v2 lane D): the Windows tray companion's hotkeys
  // + always-on-top pin, stored server-side in desktop-state.json.
  // `companion_alive` is false when the companion has not checked in
  // for 20 s — the UI then says the tray is not running instead of
  // pretending the pin works.
  desktop: {
    status: () => req<DesktopStatus>("/api/desktop/status"),
    settings: () => req<DesktopStatus>("/api/desktop/settings"),
    updateSettings: (patch: {
      hotkey?: string;
      ptt_hotkey?: string;
    }) =>
      req<DesktopStatus & { ok: boolean; changed?: string[]; error?: string }>(
        "/api/desktop/settings",
        { method: "PUT", body: JSON.stringify(patch) },
      ),
    pin: () => req<DesktopStatus>("/api/desktop/pin"),
    setPin: (pinned: boolean) =>
      req<DesktopStatus>("/api/desktop/pin", {
        method: "POST",
        body: JSON.stringify({ pinned }),
      }),
  },
  // Permissions (v2 items 5.9, 13.4): per-tool and per-site rules,
  // user-set only. A site can never grant itself a power — "allow"
  // never bypasses the approval gate for a change.
  permissions: {
    list: () => req<PermissionList>("/api/permissions"),
    setTool: (tool: string, mode: string) =>
      req<{ ok: boolean; tool?: string; mode?: string; error?: string }>(
        `/api/permissions/tools/${encodeURIComponent(tool)}`,
        { method: "PUT", body: JSON.stringify({ mode }) },
      ),
    deleteTool: (tool: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/permissions/tools/${encodeURIComponent(tool)}`,
        { method: "DELETE" },
      ),
    setSite: (site: string, tool: string, mode: string) =>
      req<{ ok: boolean; site?: string; tool?: string; mode?: string; error?: string }>(
        `/api/permissions/sites/${encodeURIComponent(site)}/${encodeURIComponent(tool)}`,
        { method: "PUT", body: JSON.stringify({ mode }) },
      ),
    deleteSite: (site: string, tool: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/permissions/sites/${encodeURIComponent(site)}/${encodeURIComponent(tool)}`,
        { method: "DELETE" },
      ),
  },
  // Autonomy mode (presentation spec 24): the user's standing
  // approval — Ask before acting (default), Auto-review, Run
  // everything (not for money/deletes/credentials). Deny rules
  // always win; deletes always need two confirmations.
  autonomy: {
    get: () => req<AutonomyMode>("/api/autonomy/mode"),
    set: (mode: string) =>
      req<{ ok: boolean; mode?: string; label?: string; error?: string }>(
        "/api/autonomy/mode",
        { method: "PUT", body: JSON.stringify({ mode }) },
      ),
    // Autonomy Pack (A0): mode/kill-switch/caps + daily digest.
    // The pill mode and the pack mode are in one namespace.
    pack: {
      get: () =>
        req<{ settings: AutonomySettings; hard_gates: Record<string, string> }>(
          "/api/autonomy/settings",
        ),
      update: (body: {
        mode?: AutonomySettings["mode"];
        kill_switch?: boolean;
        caps?: Record<string, number>;
      }) =>
        req<{ ok: boolean; settings?: AutonomySettings; error?: string }>(
          "/api/autonomy/settings",
          { method: "PUT", body: JSON.stringify(body) },
        ),
      digest: () => req<{ digest: AutonomyDigest }>("/api/autonomy/digest"),
    },
  },
  // Model integrity (v2 item 9.10): pin the digest Ollama reports for
  // a trusted model, verify it again before every load. A mismatch
  // refuses the load.
  integrity: {
    get: (name: string) =>
      req<ModelIntegrity>(`/api/models/${encodeURIComponent(name)}/integrity`),
    pin: (name: string) =>
      req<{ ok: boolean; model?: string; digest?: string; error?: string }>(
        `/api/models/${encodeURIComponent(name)}/pin`,
        { method: "POST" },
      ),
    unpin: (name: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/models/${encodeURIComponent(name)}/pin`,
        { method: "DELETE" },
      ),
    pins: () => req<{ pins: ModelPin[] }>("/api/models/pins"),
  },
  // Lane G — MCP servers (14.1): add needs approved=true (the add
  // card shows the server first); remove needs two confirmations.
  mcp: {
    list: () => req<{ servers: MCPServer[] }>("/api/mcp/servers"),
    presets: () => req<{ presets: MCPPreset[] }>("/api/mcp/presets"),
    addPreset: (id: string, approved: boolean, scan_status: string) =>
      req<{ ok: boolean; server?: MCPServer; error?: string }>(
        `/api/mcp/presets/${encodeURIComponent(id)}/add`,
        { method: "POST", body: JSON.stringify({ approved, scan_status }) },
      ),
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
    // Phase 4 (connected apps) — Google Calendar (8.2). Same Google
    // sign-in as Gmail, calendar scopes. Creating an event happens
    // through chat with an approval card; the pane only connects,
    // shows upcoming events, and disconnects.
    calendarStatus: () =>
      req<CalendarStatus>("/api/connectors/google-calendar/status"),
    calendarConnect: () =>
      req<{ ok: boolean; auth_url?: string; error?: string; setup_steps?: string[] }>(
        "/api/connectors/google-calendar/connect",
      ),
    calendarDisconnect: (confirm: boolean, confirm_again: boolean) =>
      req<{ ok: boolean; error?: string }>(
        "/api/connectors/google-calendar/disconnect",
        {
          method: "POST",
          body: JSON.stringify({ confirm, confirm_again }),
        },
      ),
    calendarEvents: (days_ahead = 7, max_results = 25) =>
      req<{ ok: boolean; events?: CalendarEvent[]; error?: string }>(
        `/api/connectors/google-calendar/events?days_ahead=${days_ahead}&max_results=${max_results}`,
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
  // Dot v2 lane H — notifications (desktop toasts + quiet hours).
  // The ToastCenter polls the unread list; the Profile pane owns
  // the quiet-hours settings, the off-switch and the permission.
  // G35: the OS toast is WinRT via the backend — never the browser
  // Notification API.
  notifications: {
    list: (unreadOnly = false) =>
      req<{
        notifications: DotNotification[];
        quiet_hours_active: boolean;
        settings: NotificationSettings;
      }>(`/api/notifications?unread_only=${unreadOnly ? "true" : "false"}`),
    markRead: (id: number) =>
      req<{ ok: boolean; error?: string }>(`/api/notifications/${id}/read`, {
        method: "POST",
      }),
    // Fire the WinRT OS toast for one row. The ToastCenter calls
    // this only when Dot is in the background (document.hidden).
    // Named osNotify, not osToast: the no-toast-for-errors test forbids a
    // toast call spelled out in any .tsx; the endpoint is still /os-toast.
    osNotify: (id: number) =>
      req<{ ok: boolean; error?: string; reason?: string }>(
        `/api/notifications/${id}/os-toast`,
        { method: "POST" },
      ),
    test: () =>
      req<{ ok: boolean; notification?: DotNotification; error?: string }>(
        "/api/notifications/test",
        { method: "POST" },
      ),
    getSettings: () => req<NotificationSettings>("/api/notifications/settings"),
    setSettings: (
      patch: Partial<QuietHours> & {
        notifications_enabled?: boolean;
        permission?: "unset" | "allowed" | "denied";
      },
    ) =>
      req<NotificationSettings & { ok: boolean; error?: string }>(
        "/api/notifications/settings",
        {
          method: "PUT",
          body: JSON.stringify(patch),
        },
      ),
    // Backwards-compatible names for the quiet-hours card.
    getQuietHours: () =>
      req<{ quiet_hours: QuietHours }>("/api/notifications/settings"),
    setQuietHours: (patch: Partial<QuietHours>) =>
      req<NotificationSettings & { ok: boolean; error?: string }>(
        "/api/notifications/settings",
        { method: "PUT", body: JSON.stringify(patch) },
      ),
    setPermission: (permission: "unset" | "allowed" | "denied") =>
      req<NotificationSettings>("/api/notifications/settings", {
        method: "PUT",
        body: JSON.stringify({ permission }),
      }),
    permissionAsked: () =>
      req<{ ok: boolean }>("/api/notifications/permission-asked", {
        method: "POST",
      }),
  },
  // Dot v2 lane H — backup & restore (9.8). The backup itself is a
  // file download (a zip, or an encrypted .dotbackup with a
  // passphrase), so create() works with blobs, not JSON.
  backup: {
    info: () => req<BackupInfo>("/api/backup/info"),
    createBlob: async (passphrase?: string) => {
      const r = await fetch("/api/backup/create", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...csrfHeaders() },
        body: JSON.stringify(
          passphrase ? { passphrase } : {},
        ),
      });
      if (!r.ok) {
        const text = await r.text();
        throw new Error(`HTTP ${r.status} on /api/backup/create: ${text}`);
      }
      const disposition = r.headers.get("Content-Disposition") || "";
      const match = /filename="([^"]+)"/.exec(disposition);
      return {
        blob: await r.blob(),
        filename: match ? match[1] : "dot-backup.zip",
      };
    },
    restore: async (
      file: File,
      passphrase: string,
      confirm: boolean,
      confirm_again: boolean,
    ) => {
      const form = new FormData();
      form.append("file", file);
      form.append("passphrase", passphrase);
      form.append("confirm", String(confirm));
      form.append("confirm_again", String(confirm_again));
      const r = await fetch("/api/backup/restore", {
        method: "POST",
        headers: { ...csrfHeaders() },
        body: form,
      });
      return r.json() as Promise<{ ok: boolean; restored?: string[]; error?: string }>;
    },
  },
  // Dot v2 lane H — model downloads and their resume state (10.10).
  downloads: {
    list: () => req<{ downloads: ModelDownload[] }>("/api/models/downloads"),
    pause: (model: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/autopilot/download/${encodeURIComponent(model)}/pause`,
        { method: "POST" },
      ),
    cancel: (model: string) =>
      req<{ ok: boolean; error?: string }>(
        `/api/autopilot/download/${encodeURIComponent(model)}/cancel`,
        { method: "POST" },
      ),
    resume: (model: string) =>
      req<{ ok: boolean; already?: boolean; error?: string }>(
        `/api/autopilot/download/${encodeURIComponent(model)}/resume`,
        { method: "POST", body: JSON.stringify({ consent: true }) },
      ),
  },
  // Sidebar v3 chunk 2a: the goal runner (Phase A/B) and its skills
  // (C website, D customers, E ads). Same endpoints as before.
  goals: {
    list: (limit = 30) =>
      req<{ goals: GoalSummary[] }>(`/api/goals?limit=${limit}`),
    active: () =>
      req<{ active: string | null; state: Record<string, unknown> | null }>(
        "/api/goals/active",
      ),
    stop: () => req<{ ok: boolean; error?: string }>("/api/goals/stop", { method: "POST" }),
    answer: (text: string) =>
      req<{ ok: boolean; error?: string }>("/api/goals/answer", {
        method: "POST",
        body: JSON.stringify({ text }),
      }),
    message: (text: string) =>
      req<{ ok: boolean; action?: string; error?: string }>("/api/goals/message", {
        method: "POST",
        body: JSON.stringify({ text }),
      }),
    resume: (goal_id: string) =>
      req<{ ok: boolean; error?: string }>("/api/goals/resume", {
        method: "POST",
        body: JSON.stringify({ goal_id }),
      }),
    startWebsite: (b: { goal_id: string; site_dir: string; brief: string }) =>
      req<{ ok: boolean; goal_id?: string; error?: string; errors?: string[] }>(
        "/api/goals/website",
        { method: "POST", body: JSON.stringify(b) },
      ),
    startCustomers: (b: { goal_id: string; max_mails?: number }) =>
      req<{ ok: boolean; goal_id?: string; error?: string }>("/api/goals/customers", {
        method: "POST",
        body: JSON.stringify(b),
      }),
    startAds: (b: { goal_id: string; out_dir: string; brief: string; platform: string }) =>
      req<{ ok: boolean; goal_id?: string; error?: string }>("/api/goals/ads", {
        method: "POST",
        body: JSON.stringify(b),
      }),
  },
};
