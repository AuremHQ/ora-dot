export interface ChatMessage {
  role: string;
  content: string;
  skill?: string;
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
};
