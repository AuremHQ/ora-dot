import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  formatBytes,
  type Approval,
  type AuditEvent,
  type ChatMessage,
  type ChatRun,
  type ConversationListItem,
  type ContextUsage,
  type GpuStatus,
  type Health,
  type ModelInfo,
  type RunFailure,
  type ScheduledTask,
  type Skill,
  type TraceEntry,
} from "./api/client";
import ApprovalCard from "./components/ApprovalCard";
import ApprovalsPane from "./components/ApprovalsPane";
import ErrorBoundary from "./components/ErrorBoundary";
import FailureCard from "./components/FailureCard";
import ModelSelect from "./components/ModelSelect";
import BrowserAgentPane from "./components/BrowserAgentPane";
import CitedSourcesPane from "./components/CitedSourcesPane";
import DevicesPane from "./components/DevicesPane";
import DocumentsPane from "./components/DocumentsPane";
import DropInboxPane from "./components/DropInboxPane";
import Inspector from "./components/Inspector";
import MemoryPane from "./components/MemoryPane";
import NotesPane from "./components/NotesPane";
import ProfilePane from "./components/ProfilePane";
import ScheduledTasksPane from "./components/ScheduledTasksPane";
import Sidebar from "./components/Sidebar";
import SkillsPane from "./components/SkillsPane";
import StructuredAnswer, {
  sourcesFromActions,
} from "./components/StructuredAnswer";
import StudioPane from "./components/StudioPane";
import VaultPane from "./components/VaultPane";
import VoicePane from "./components/VoicePane";
import { SECTIONS, type SectionId } from "./sections";
import { useCompactSidebar } from "./hooks/useCompactSidebar";

/** ORA Dot — chat-first layout.
 *
 * Sidebar (14 sections) | centre (chat or a section) | Activity panel
 * (audit log, always open on desktop). Chat keeps the P1 run flow:
 * POST /api/chat returns at once, the reply arrives by polling, Stop
 * stops only that run. Answers show source cards built from what the
 * run actually read; an answer that read nothing is shown uncited.
 * Voice is live for read-aloud + push-to-talk (browser speech);
 * live conversation is honestly Coming Soon — no ASR/TTS engine on
 * the PC yet. Approvals are real (Dot v2): a change shows an
 * exact action card and runs only on Approve; deletes need two
 * confirmations; approved changes get a 60-second Undo. */

const RUN_STEPS = ["Queued", "Reading documents", "Generating"];

function stepIndex(stage: string): number {
  if (stage === "queued") return 0;
  if (stage === "generating") return 2;
  return 1;
}

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [ownerName, setOwnerName] = useState("");
  const [setupNeeded, setSetupNeeded] = useState<boolean | null>(null);
  const [setupName, setSetupName] = useState("");
  const [setupModel, setSetupModel] = useState("qwen3:8b");
  const [setupBusy, setSetupBusy] = useState(false);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [chat, setChat] = useState<ChatMessage[]>([]);
  // P2: excerpts opened from a citation card, keyed by passage ID.
  const [openExcerpts, setOpenExcerpts] = useState<Record<string, string>>({});
  const [excerptMissing, setExcerptMissing] = useState<Record<string, boolean>>({});
  const [input, setInput] = useState("");
  const [skillId, setSkillId] = useState("");
  const [sending, setSending] = useState(false);
  const [running, setRunning] = useState<ChatRun | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  // House rule 3 (older chats never vanish): the stored conversation
  // list, and the Browser Agent prefill from a chat handoff offer.
  const [conversations, setConversations] = useState<ConversationListItem[]>([]);
  const [browserAgentTask, setBrowserAgentTask] = useState("");
  const [browserAgentRunId, setBrowserAgentRunId] = useState<number | null>(null);
  // Lane A (streaming + context): the live streamed text for this
  // turn (from the SSE stream — faster than the 700 ms poll), the
  // context usage of the current conversation (the meter), the GPU
  // state (the top-bar pill), the installed models (the picker),
  // and the stored session summary ("pick up where you left off").
  const [liveText, setLiveText] = useState("");
  // Part E spec 18: the live tool-call trace for the running turn
  // (SSE first, polled run.tool_trace as fallback).
  const [liveTrace, setLiveTrace] = useState<TraceEntry[]>([]);
  // Part E G23: the SSE cancel, so Stop drops the browser's stream
  // at once instead of waiting for the stop round-trip.
  const streamCancelRef = useRef<(() => void) | null>(null);
  // Part E spec 8: the prompt of the running turn, so a failure
  // card can Retry it without retyping; and the failure count per
  // prompt, so the second failure changes the offer.
  const runPromptRef = useRef("");
  const retryCountRef = useRef(new Map<string, number>());
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const [ctxUsage, setCtxUsage] = useState<ContextUsage | null>(null);
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [installedModels, setInstalledModels] = useState<ModelInfo[]>([]);
  const [resumeSummary, setResumeSummary] = useState<string | null>(null);
  const [resumeDismissed, setResumeDismissed] = useState(false);
  const [error, setError] = useState("");
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [section, setSection] = useState<SectionId>("chat");
  // Inspector: CLOSED by default (preview has no inspector column —
  // it only narrows the chat). Opened from the top-bar Activity
  // button; below 768px it is a fixed overlay.
  const [activityOpen, setActivityOpen] = useState<boolean>(false);
  const [sideOpen, setSideOpen] = useState(false);
  // Compact UI: sidebar rail state (localStorage pref + auto-collapse
  // below 1180px + Ctrl+B) and the dark/light theme (dark default,
  // remembered in localStorage).
  const { collapsed: sidebarCollapsed, toggle: toggleSidebar } =
    useCompactSidebar();
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    try {
      return window.localStorage.getItem("ora-dot-theme") === "light"
        ? "light"
        : "dark";
    } catch {
      return "dark";
    }
  });
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      window.localStorage.setItem("ora-dot-theme", theme);
    } catch {
      // Storage unavailable — the theme still applies this session.
    }
  }, [theme]);
  const [openDocId, setOpenDocId] = useState<number | null>(null);
  const [pendingFile, setPendingFile] = useState("");
  const [chatDragging, setChatDragging] = useState(false);
  const chatDragDepth = useRef(0);
  // Plain-paper chat: the thread always stays scrolled to the
  // newest message (Teji, 2026-11-26 22:13) — on every new message,
  // unconditionally, not only when already near the bottom.
  const threadRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const t = threadRef.current;
    if (t) t.scrollTop = t.scrollHeight;
  }, [chat, running]);
  // Dot v2 approvals + scheduled tasks — real server state, polled
  // with the audit log. `remaining` is the client-side 60-second
  // Undo countdown (seconds left), started at Approve and ticked
  // down here; the server's undo_until is the authority.
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [approvalsLoading, setApprovalsLoading] = useState(true);
  const [tasks, setTasks] = useState<ScheduledTask[]>([]);
  const [tasksLoading, setTasksLoading] = useState(true);
  // Drop Inbox: new-arrival badge count, polled with the audit log.
  const [inboxNew, setInboxNew] = useState(0);

  const loadConversations = useCallback(() => {
    api.conversations
      .list()
      .then((r) => setConversations(r.conversations))
      .catch(() => {});
  }, []);

  const loadConversation = useCallback(async (id: string) => {
    try {
      const d = await api.conversations.get(id);
      setChat(
        d.messages.map((m) => ({
          role: m.role,
          content: m.content,
        })),
      );
      setConversationId(d.id);
      // Lane A (3.2): reopening a chat with a stored summary shows
      // the "picking up where you left off" note once.
      if (d.summary) setResumeSummary(d.summary);
      setResumeDismissed(false);
    } catch {
      // A missing conversation is not an error to show — the chat
      // just starts fresh.
    }
  }, []);

  // House rule 3: restore the last conversation on load — the chat
  // window must never start blank while older chats exist in the
  // database. The id lives in localStorage only (a pointer, never
  // the messages themselves).
  useEffect(() => {
    loadConversations();
    let last: string | null = null;
    try {
      last = window.localStorage.getItem("ora-dot-conversation-id");
    } catch {
      last = null;
    }
    if (last) loadConversation(last);
  }, [loadConversations, loadConversation]);

  useEffect(() => {
    try {
      if (conversationId) {
        window.localStorage.setItem(
          "ora-dot-conversation-id",
          conversationId,
        );
      } else {
        window.localStorage.removeItem("ora-dot-conversation-id");
      }
    } catch {
      // Storage unavailable — the chat still works this session.
    }
  }, [conversationId]);

  function newChat() {
    // Explicit user action only — nothing ever clears a chat on its own.
    setChat([]);
    setConversationId(null);
    setBrowserAgentRunId(null);
  }

  const loadAudit = useCallback(() => {
    api.audit(50).then((r) => setAudit(r.events)).catch(() => {});
  }, []);

  const loadApprovals = useCallback(() => {
    api.approvals
      .list()
      .then((r) => {
        setApprovals((prev) =>
          r.approvals.map((a) => {
            const old = prev.find((p) => p.id === a.id);
            // Keep the live countdown when the poll returns the same
            // executed approval; start it from undo_until otherwise.
            if (
              a.status === "executed" &&
              a.undoable &&
              a.undo_until
            ) {
              if (old?.remaining !== undefined && old.status === "executed") {
                return { ...a, remaining: old.remaining };
              }
              const left = Math.max(
                0,
                Math.ceil(
                  (new Date(a.undo_until).getTime() - Date.now()) / 1000,
                ),
              );
              return { ...a, remaining: left };
            }
            return a;
          }),
        );
        setApprovalsLoading(false);
      })
      .catch(() => setApprovalsLoading(false));
  }, []);

  const loadInboxNew = useCallback(() => {
    api.dropInbox
      .status()
      .then((r) => setInboxNew(r.new_count))
      .catch(() => {});
  }, []);

  const loadTasks = useCallback(() => {
    api.tasks
      .list()
      .then((r) => {
        setTasks(r.tasks);
        setTasksLoading(false);
      })
      .catch(() => setTasksLoading(false));
  }, []);

  useEffect(() => {
    api.health().then(setHealth).catch((e) => setError(String(e)));
    api.setup
      .status()
      .then((s) => {
        setSetupNeeded(!s.setup_done);
        if (s.owner) setOwnerName(s.owner.name);
      })
      .catch(() => setSetupNeeded(false));
    api.skills().then((r) => setSkills(r.skills)).catch(() => {});
    loadAudit();
    loadApprovals();
    loadTasks();
    loadInboxNew();
    const t = setInterval(() => {
      loadAudit();
      loadApprovals();
      loadTasks();
      loadInboxNew();
    }, 3000);
    return () => clearInterval(t);
  }, [loadAudit, loadApprovals, loadTasks, loadInboxNew]);

  // Lane A (10.1): measured reply timing as plain text, e.g.
  // "First token 0.8s · full reply 12.3s". ttft is null when the
  // adapter did not stream (no first token to measure) — then only
  // the full-reply time is shown, never an invented TTFT.
  function formatTiming(ttftMs: number | null | undefined,
                        totalMs: number | null | undefined): string {
    const secs = (ms: number) => `${(ms / 1000).toFixed(1)}s`;
    if (ttftMs != null && totalMs != null) {
      return `First token ${secs(ttftMs)} · full reply ${secs(totalMs)}`;
    }
    if (totalMs != null) return `Full reply ${secs(totalMs)}`;
    return "";
  }

  // Lane A (10.9/10.11): GPU state (10 s poll — the VRAM number
  // only changes while a model loads or generates) and the
  // installed-model list for the picker (once, plus whenever the
  // health model changes).
  useEffect(() => {
    api.gpu().then(setGpu).catch(() => {});
    api.models().then((r) => setInstalledModels(r.models ?? [])).catch(() => {});
    const t = setInterval(() => {
      api.gpu().then(setGpu).catch(() => {});
      // Part E spec 20: the Local / Ollama-down pill must turn
      // within seconds of Ollama dying — health was fetched once
      // on mount, so refresh it on the same tick.
      api.health().then(setHealth).catch(() => {});
    }, 10000);
    return () => clearInterval(t);
  }, []);

  async function switchModel(name: string): Promise<boolean> {
    if (!name || name === health?.model) return false;
    try {
      const r = await api.selectModel(name);
      if (r.ok) {
        setHealth((h) => (h ? { ...h, model: r.model } : h));
        setError("");
        return true;
      }
      setError(r.error || "Could not switch model.");
      return false;
    } catch (e) {
      setError(String(e));
      return false;
    }
  }

  async function handleModelChange(name: string) {
    await switchModel(name);
  }

  // Part E spec 8: failures of one prompt in a row. The second
  // failure changes the offer on the card.
  function recordFailure(prompt: string): number {
    const next = (retryCountRef.current.get(prompt) ?? 0) + 1;
    retryCountRef.current.set(prompt, next);
    return next;
  }

  // Poll a running chat run for its real stage; append the reply only
  // when the run reaches a terminal state.
  useEffect(() => {
    if (!running) return;
    const t = setInterval(async () => {
      try {
        const s = await api.chatRun(running.run_id);
        setRunning(s);
        if (s.status === "done" || s.status === "error" || s.status === "cancelled") {
          clearInterval(t);
          setLiveText("");
          setLiveTrace([]);
          const prompt = runPromptRef.current;
          const trace = s.tool_trace ?? [];
          if (s.status === "done" && s.result?.reply) {
            if (s.result.status === "failed") {
              // Part E spec 8/20: a failed turn keeps its plain reply
              // text AND gets a failure card with Retry under it —
              // never a dead end, never a bare code.
              const failure = {
                kind: "model_error",
                title: "The model could not answer",
                detail: s.result.reply,
                safe: "Nothing was changed. Your message and history are kept.",
                ...(s.result.failure ?? {}),
                prompt,
                attempts: recordFailure(prompt),
              } as RunFailure;
              setChat((c) => [
                ...c,
                {
                  role: "assistant",
                  content: s.result!.reply as string,
                  received_at: new Date().toISOString(),
                  // Lane A (10.1): measured timing, from the run itself.
                  timing: formatTiming(s.result!.ttft_ms, s.result!.total_ms),
                  failure,
                  trace,
                },
              ]);
            } else {
              retryCountRef.current.delete(prompt);
              setChat((c) => [
                ...c,
                {
                  role: "assistant",
                  content: s.result!.reply as string,
                  skill: s.result!.skill,
                  structured: s.result!.structured,
                  actions: s.result!.actions,
                  citations: s.result!.citations ?? [],
                  citations_invalid: s.result!.citations_invalid ?? [],
                  missing_evidence: s.result!.missing_evidence ?? false,
                  browser_agent_offer: s.result!.browser_agent_offer ?? null,
                  browser_agent_run_id: s.result!.browser_agent_run_id ?? null,
                  received_at: new Date().toISOString(),
                  // Lane A (10.1): measured timing, from the run itself.
                  timing: formatTiming(s.result!.ttft_ms, s.result!.total_ms),
                  // Part E spec 18: the trace receipt for this turn.
                  trace,
                },
              ]);
            }
            if (s.result.conversation_id) {
              setConversationId(s.result.conversation_id);
              // Lane A (3.7): refresh the meter from the stored
              // history, which now includes this reply.
              api.conversations
                .get(s.result.conversation_id)
                .then((d) => {
                  setCtxUsage(d.context ?? null);
                  if (d.summary) setResumeSummary(d.summary);
                })
                .catch(() => {});
            }
            loadConversations();
          } else if (s.status === "cancelled") {
            // Lane A (1.15): Stop keeps the partial reply — the
            // streamed text so far, plus the marker. With no
            // streamed text, the marker alone (as before).
            const partial = (s.partial_reply || "").trim();
            setChat((c) => [
              ...c,
              {
                role: "assistant",
                content: partial
                  ? `${partial}\n\nCancelled — this answer was stopped before it finished.`
                  : "Cancelled — this answer was stopped before it finished.",
                received_at: new Date().toISOString(),
                timing: formatTiming(s.ttft_ms, s.total_ms),
                trace,
              },
            ]);
          } else if (s.status === "error") {
            // Part E spec 8: a run that died gets a failure card,
            // not a bare "Error: ..." line.
            setChat((c) => [
              ...c,
              { role: "assistant",
                content: "Something went wrong while Dot was working.",
                received_at: new Date().toISOString(),
                timing: formatTiming(s.ttft_ms, s.total_ms),
                failure: {
                  kind: "run_error",
                  title: "Something went wrong while Dot was working.",
                  detail: s.error || "chat run failed",
                  safe: "Nothing was changed. Your message and history are kept.",
                  prompt,
                  attempts: recordFailure(prompt),
                },
                trace },
            ]);
          }
          setRunning(null);
          loadAudit();
        }
      } catch (e) {
        clearInterval(t);
        setError(String(e));
        setRunning(null);
      }
    }, 700);
    return () => clearInterval(t);
  }, [running, loadAudit]);

  // Lane A (1.1): live token stream for the running turn. The SSE
  // endpoint sends each new slice as it arrives; the poll loop above
  // stays the authority for the terminal state, so a dropped stream
  // loses nothing. The running box shows liveText first (fastest),
  // falling back to the polled partial_reply. Part E spec 18: the
  // tool-call trace rides the same stream.
  useEffect(() => {
    if (!running) return;
    setLiveText("");
    setLiveTrace([]);
    const cancel = api.chatStream(running.run_id, (e) => {
      if (e.type === "token" && typeof e.text === "string") {
        setLiveText((prev) => (e.reset ? e.text! : prev + e.text!));
      } else if (e.type === "tool" && Array.isArray(e.trace)) {
        setLiveTrace(e.trace);
      } else if (e.type === "done") {
        setLiveText("");
      }
    });
    // Part E G23: Stop drops the browser's stream at once — the
    // cancel lives in a ref so stop() can call it directly.
    streamCancelRef.current = cancel;
    return () => {
      streamCancelRef.current = null;
      cancel();
    };
  }, [running]);

  // Undo countdown: starts at Approve (60 seconds), ticks down once
  // a second. At zero the card shows the action as final.
  useEffect(() => {
    const t = setInterval(() => {
      setApprovals((prev) =>
        prev.map((a) => {
          if (
            a.status !== "executed" ||
            !a.undoable ||
            a.remaining === undefined ||
            a.remaining <= 0
          ) {
            return a;
          }
          if (a.remaining <= 1) {
            return { ...a, status: "expired", remaining: 0 };
          }
          return { ...a, remaining: a.remaining - 1 };
        }),
      );
    }, 1000);
    return () => clearInterval(t);
  }, []);

  async function handleApprove(id: number, credentialAuthorized = false,
                               autoResumeBrowserAgent = false) {
    try {
      const res = await api.approvals.approve(id, credentialAuthorized);
      if (!res.ok || !res.approval) {
        setError(res.error || "Could not approve.");
        return;
      }
      const next = res.approval;
      setApprovals((prev) =>
        prev.map((a) =>
          a.id === id
            ? next.status === "executed" && next.undoable
              ? { ...next, remaining: 60 }
              : next
            : a,
        ),
      );
      if (res.note) setError(res.note);
      // House rule 2 (cards in chat): approving a browser-agent step
      // from the chat card must continue the run — the user already
      // approved the step, so resume it here. The Browser Agent pane
      // does its own resume after its card, so this runs only for
      // the chat dock (autoResumeBrowserAgent).
      if (autoResumeBrowserAgent && next.run_id?.startsWith("browser-agent-")) {
        const runId = Number(next.run_id.replace("browser-agent-", ""));
        if (runId) {
          try {
            await api.browserAgent.resume(runId);
          } catch {
            // The run may already have moved on — the pane shows its
            // real state; a failed resume here is not an error to show.
          }
        }
      }
      loadAudit();
    } catch (e) {
      setError(String(e));
    }
  }

  // House rule 2: save a credential for a browser-agent run, from
  // the card in chat. The secret goes to the existing run-only
  // endpoint (memory only, never stored, never logged) — the same
  // endpoint the Browser Agent pane's secret box uses.
  async function handleSaveSecret(
    runId: number,
    name: string,
    value: string,
  ): Promise<string> {
    try {
      const r = await api.browserAgent.secret(runId, name, value);
      if (r.ok) return `Secret '${name}' given — for this run only.`;
      return r.error || "Could not give the secret.";
    } catch (e) {
      return e instanceof Error ? e.message : "Could not give the secret.";
    }
  }

  async function handleReject(id: number) {
    try {
      const res = await api.approvals.reject(id);
      if (!res.ok || !res.approval) {
        setError(res.error || "Could not reject.");
        return;
      }
      setApprovals((prev) =>
        prev.map((a) => (a.id === id ? res.approval! : a)),
      );
      loadAudit();
    } catch (e) {
      setError(String(e));
    }
  }

  async function handleUndo(id: number) {
    try {
      const res = await api.approvals.undo(id);
      if (!res.ok || !res.approval) {
        setError(res.error || "Could not undo.");
        return;
      }
      setApprovals((prev) =>
        prev.map((a) => (a.id === id ? res.approval! : a)),
      );
      loadAudit();
    } catch (e) {
      setError(String(e));
    }
  }

  async function handleTaskCreate(
    name: string,
    instruction: string,
    schedule_kind: string,
    schedule_value: string,
  ) {
    try {
      const res = await api.tasks.create(
        name,
        instruction,
        schedule_kind,
        schedule_value,
      );
      if (!res.ok || !res.task) {
        setError(res.error || "Could not add the task.");
        return;
      }
      setTasks((prev) => [...prev, res.task!]);
    } catch (e) {
      setError(String(e));
    }
  }

  async function handleTaskToggle(id: number, enabled: boolean) {
    try {
      const res = await api.tasks.update(id, { enabled });
      if (!res.ok || !res.task) {
        setError(res.error || "Could not update the task.");
        return;
      }
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? res.task! : t)),
      );
    } catch (e) {
      setError(String(e));
    }
  }

  async function handleTaskDelete(id: number) {
    try {
      const res = await api.tasks.remove(id);
      if (!res.ok) {
        setError(res.error || "Could not delete the task.");
        return;
      }
      setTasks((prev) => prev.filter((t) => t.id !== id));
    } catch (e) {
      setError(String(e));
    }
  }

  async function handleTaskRunNow(id: number) {
    try {
      const res = await api.tasks.runNow(id);
      if (!res.ok || !res.task) {
        setError(res.error || "Could not run the task.");
        return;
      }
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? res.task! : t)),
      );
      loadAudit();
    } catch (e) {
      setError(String(e));
    }
  }

  // Part E spec 18: the user message that started the turn a given
  // assistant message belongs to — for the trace receipt's Retry.
  function promptForMessage(index: number): string {
    for (let j = index - 1; j >= 0; j--) {
      if (chat[j].role === "user") return chat[j].content;
    }
    return "";
  }

  // P2: open the actual excerpt for one citation, from the server —
  // the passage is re-read from the store, so it works after a
  // restart too. A passage that no longer resolves says so plainly.
  async function openExcerpt(passageId: string) {
    try {
      const d = await api.citations.get(passageId);
      setOpenExcerpts((o) => ({ ...o, [passageId]: d.citation.excerpt }));
    } catch {
      setExcerptMissing((o) => ({ ...o, [passageId]: true }));
    }
  }

  function hideExcerpt(passageId: string) {
    setOpenExcerpts((o) => {
      const next = { ...o };
      delete next[passageId];
      return next;
    });
  }

  // Part E spec 8: start a run for a prompt. `appendUser` is false
  // for Retry — the user message is already in the thread, and
  // duplicating it would lie about what was asked. `force` is for
  // Retry only: it skips the Ollama-down guard, because retrying IS
  // the probe for whether Ollama is back — a still-down Ollama
  // fails fast with a new card, which is the correct outcome.
  async function startRun(text: string, appendUser: boolean,
                          force = false) {
    if (!text || sending || running || (ollamaDown && !force)) return;
    if (appendUser) setChat((c) => [...c, { role: "user", content: text }]);
    setSending(true);
    setError("");
    runPromptRef.current = text;
    // Lane A: a new turn starts with a blank live bubble.
    setLiveText("");
    setLiveTrace([]);
    try {
      const r = await api.chatStart(text, conversationId, skillId || null);
      if (r.conversation_id) setConversationId(r.conversation_id);
      setRunning(r);
    } catch (e) {
      // Part E spec 8: a turn that never started gets a failure
      // card in the thread, not a banner — the prompt is preserved.
      setChat((c) => [
        ...c,
        {
          role: "assistant",
          content: "Dot could not start that turn.",
          received_at: new Date().toISOString(),
          failure: {
            kind: "send_failed",
            title: "Dot could not start that turn.",
            detail: String(e),
            safe: "Nothing was sent. Your message is kept.",
            prompt: text,
            attempts: recordFailure(text),
          },
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  // Clear the thread (preview's Clear button): messages go away and
  // the empty state returns. Disabled while a run is in progress.
  function clearChat() {
    if (running || sending) return;
    setChat([]);
    setConversationId(null);
    setError("");
  }

  async function send(text?: string) {
    const message = (text ?? input).trim();
    if (!message) return;
    setInput("");
    await startRun(message, true);
  }

  // Part E spec 8: Retry resends the preserved prompt — no retype,
  // no duplicate user bubble.
  async function retryTurn(prompt: string) {
    await startRun(prompt, false, true);
  }

  // Part E spec 8: switch model, then retry with the same prompt.
  async function retryWithModel(prompt: string, model: string) {
    if (await switchModel(model)) await startRun(prompt, false, true);
  }

  // Part E spec 8: load the preserved prompt into the composer so
  // the user can edit it before resending.
  function editPrompt(prompt: string) {
    setInput(prompt);
    composerRef.current?.focus();
  }

  async function stop() {
    if (!running) return;
    // Part E G23: drop the browser's SSE stream at once, then tell
    // the server — the generate stops, it is not just hidden.
    streamCancelRef.current?.();
    try {
      await api.chatStop(running.run_id);
    } catch (e) {
      setError(String(e));
    }
    // Lane A (1.15): do NOT setRunning(null) here. The poll loop
    // above owns the terminal transition: its next tick sees the
    // run "cancelled" and appends the partial reply + marker to
    // the thread. Clearing running here would tear the interval
    // down first and the partial reply would vanish from the
    // thread until a reload (the bug this fixes).
  }

  // Chat upload: the file becomes a Document (.txt/.md only) and the
  // chip confirms it. Dot can then cite it like any document.
  async function uploadChatFile(f: File) {
    if (!/\.txt$/i.test(f.name) && !/\.md$/i.test(f.name)) {
      setError(
        `Only .txt and .md files can be uploaded. “${f.name}” was not uploaded.`,
      );
      return;
    }
    try {
      const text = await f.text();
      const title = f.name.replace(/\.(txt|md)$/i, "") || f.name;
      const r = await api.documents.create(title, text);
      if (!r.ok) setError(r.error || "Could not save the document.");
      else setPendingFile(f.name);
    } catch (e) {
      setError(String(e));
    }
  }

  function handleSelect(id: SectionId) {
    setSection(id);
    setSideOpen(false);
  }

  async function saveSetup() {
    if (!setupName.trim() || setupBusy) return;
    setSetupBusy(true);
    setError("");
    try {
      const r = await api.setup.createOwner(setupName.trim(), setupModel);
      if (!r.ok) setError(r.error || "Could not finish setup.");
      else {
        setOwnerName(setupName.trim());
        setSetupNeeded(false);
        api.health().then(setHealth).catch(() => undefined);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setSetupBusy(false);
    }
  }

  const approvalsPending = approvals.filter(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  ).length;
  // Ollama gate: the Local pill and the chat composer trust only a
  // real /api/health answer. health === null means "not answered
  // yet" (still loading) — chat stays usable until a real answer
  // says Ollama is down, so a slow first load never locks the user
  // out. When Ollama IS down, chat is disabled and says so — no
  // invented reply, no wasted run.
  const ollamaDown = health !== null && !health.ollama_available;
  const firstWaiting = approvals.find(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  );
  const headerTitle =
    SECTIONS.find((s) => s.id === section)?.label ?? "Chat";

  if (setupNeeded === null) {
    return (
      <div className="setup">
        <h1>ORA Dot</h1>
        <p className="hint">Loading…</p>
      </div>
    );
  }

  // First launch: the owner sets up the app before anything else.
  // This screen only ever appears on the desktop itself — owner
  // setup is refused over the tunnel or the local network.
  if (setupNeeded) {
    return (
      <div className="app">
        <div className="setup">
          <h1>Welcome to ORA Dot</h1>
          <p className="hint">
            First launch — tell the app who its owner is. This stays on
            this computer and is never sent anywhere.
          </p>
          {error && <p className="error">{error}</p>}
          <div className="form">
            <input
              value={setupName}
              onChange={(e) => setSetupName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && saveSetup()}
              placeholder="Your name — e.g. Teji"
              autoFocus
            />
            <input
              value={setupModel}
              onChange={(e) => setSetupModel(e.target.value)}
              placeholder="Default model — e.g. qwen3:8b"
              title="The Ollama model ORA dot uses. It must be pulled in Ollama first."
            />
            <button onClick={saveSetup} disabled={setupBusy || !setupName.trim()}>
              {setupBusy ? "Setting up…" : "Set up ORA Dot"}
            </button>
          </div>
          <p className="hint">
            ORA Dot only acts when you ask — a change needs your approval
            on its action card, and a delete needs two confirmations.
            Everything it does is written in the audit log.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div
      className={`app${sidebarCollapsed ? " nav-rail" : ""}${activityOpen ? "" : " inspector-closed"}${sideOpen ? " side-open" : ""}`}
    >
      <Sidebar
        section={section}
        onSelect={handleSelect}
        approvalsPending={approvalsPending}
        inboxNew={inboxNew}
        ownerName={ownerName}
        collapsed={sidebarCollapsed}
      />
      {sideOpen && (
        <div
          className="backdrop"
          onClick={() => setSideOpen(false)}
          aria-hidden="true"
        />
      )}
      {/* Part E spec 21: the crash boundary wraps the main chat
          column only — the sidebar lives outside it, so a crash in
          the chat never takes the navigation (or the thread) with it. */}
      <ErrorBoundary>
      <div className="main">
        <header className="top">
          <button
            type="button"
            className="icon-btn menu-btn"
            onClick={() => setSideOpen(true)}
            aria-label="Open navigation"
          >
            ☰ Menu
          </button>
          <button
            type="button"
            className="icon-btn sidebar-toggle"
            onClick={toggleSidebar}
            aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={
              sidebarCollapsed
                ? "Expand sidebar (Ctrl+B)"
                : "Collapse sidebar (Ctrl+B)"
            }
          >
            {sidebarCollapsed ? "»" : "«"}
          </button>
          <h1>{headerTitle}</h1>
          <div className="header-actions">
            <select
              className="skill-select"
              value={skillId}
              onChange={(e) => setSkillId(e.target.value)}
              aria-label="Skill"
            >
              <option value="">Auto — Dot picks the skill</option>
              {skills.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name} — {s.description}
                </option>
              ))}
            </select>
            <span className="model">
              {health ? (
                health.ollama_available ? (
                  <span className="pill-local">Local</span>
                ) : (
                  <span className="pill-offline">Ollama down</span>
                )
              ) : null}
              {installedModels.length > 0 ? (
                <ModelSelect
                  models={installedModels}
                  value={health?.model ?? ""}
                  onChange={handleModelChange}
                />
              ) : (
                <>{health ? `model ${health.model}` : "model …"}</>
              )}
            </span>
            {/* Lane A (10.9): GPU-busy / VRAM, from the live system.
                Hidden while Ollama is down (the pill above says so). */}
            {gpu && gpu.ollama_available && (
              <span
                className={`gpu-pill${gpu.busy ? " busy" : ""}`}
                title={
                  gpu.models_loaded.length > 0
                    ? `Loaded: ${gpu.models_loaded
                        .map((m) => m.name)
                        .join(", ")}`
                    : "No model loaded right now"
                }
              >
                {gpu.busy
                  ? "GPU busy"
                  : gpu.vram_bytes > 0
                    ? `GPU free · VRAM ${formatBytes(gpu.vram_bytes)}`
                    : "GPU free"}
              </span>
            )}
            {/* NOTE (rebase onto #45): no Scheduler pill here —
                #45's preview-match test forbids it in the top bar;
                scheduler state lives in ScheduledTasksPane. */}
            <button
              type="button"
              className="icon-btn approvals-btn"
              onClick={() => setSection("approvals")}
              aria-label={
                approvalsPending > 0
                  ? `Approvals, ${approvalsPending} waiting`
                  : "Approvals"
              }
            >
              Approvals
              {approvalsPending > 0 && (
                <span className="tag count">{approvalsPending}</span>
              )}
            </button>
            <button
              type="button"
              className="icon-btn theme-btn"
              onClick={() =>
                setTheme((t) => (t === "dark" ? "light" : "dark"))
              }
              aria-label={
                theme === "dark"
                  ? "Switch to light theme"
                  : "Switch to dark theme"
              }
              title={
                theme === "dark"
                  ? "Switch to light theme"
                  : "Switch to dark theme"
              }
            >
              {theme === "dark" ? "Light" : "Dark"}
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={() => setActivityOpen((v) => !v)}
            >
              {activityOpen ? "Hide Activity" : "Activity"}
            </button>
          </div>
        </header>

        {error && section !== "documents" && (
          <p className="error" style={{ padding: "10px 28px 0" }}>
            {error}
          </p>
        )}

        {section === "chat" ? (
          <>
            <div className="actions" style={{ padding: "8px 28px 0", gap: 8 }}>
              <select
                className="skill-select"
                value={conversationId ?? ""}
                onChange={(e) => {
                  if (e.target.value) loadConversation(e.target.value);
                }}
                aria-label="Past chats"
                title="Older chats — nothing is ever deleted"
              >
                <option value="" disabled>
                  {conversations.length > 0
                    ? "Past chats — pick one to reopen"
                    : "No past chats yet"}
                </option>
                {conversations.map((c) => (
                  <option
                    key={c.id}
                    value={c.id}
                    title={c.summary || undefined}
                  >
                    {c.title || "Chat"} ({c.message_count})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn"
                onClick={newChat}
                disabled={chat.length === 0 && !conversationId}
              >
                New chat
              </button>
            </div>
            <div
              ref={threadRef}
              className={`thread dropzone${chatDragging ? " dragging" : ""}`}
              role="log"
              aria-label="Chat history"
              onDragOver={(e) => {
                e.preventDefault();
                chatDragDepth.current += 1;
                setChatDragging(true);
              }}
              onDragLeave={() => {
                chatDragDepth.current = Math.max(0, chatDragDepth.current - 1);
                if (chatDragDepth.current === 0) setChatDragging(false);
              }}
              onDrop={(e) => {
                e.preventDefault();
                chatDragDepth.current = 0;
                setChatDragging(false);
                const f = e.dataTransfer.files?.[0];
                if (f) uploadChatFile(f);
              }}
            >
              <div className="col">
                {/* Lane A (3.2): pick up where you left off — the
                    stored summary of this conversation's earlier
                    turns, shown once when a chat with a summary is
                    reopened. Dismissible; Dot already has the
                    summary in context either way. */}
                {resumeSummary && !resumeDismissed && chat.length > 0 && (
                  <div className="resume-note">
                    <span>
                      <b>Picking up where you left off: </b>
                      {resumeSummary}
                    </span>
                    <button
                      type="button"
                      onClick={() => setResumeDismissed(true)}
                      aria-label="Dismiss summary"
                    >
                      ✕
                    </button>
                  </div>
                )}
                {chat.length === 0 && !running && (
                  <div className="chat-welcome">
                    <b>Ask Dot anything about your documents.</b>
                    <p style={{ marginTop: 6 }}>
                      Start with a question — or add a document first, then
                      ask about it. Answers show the source they came from;
                      an answer without a source is marked clearly.
                    </p>
                  </div>
                )}
                {chat.map((m, i) =>
                  m.role === "user" ? (
                    <div key={i} className="msg-user">
                      {m.content}
                    </div>
                  ) : (
                    <div
                      key={i}
                      className={`answer${
                        sourcesFromActions(m.actions).length === 0 &&
                        (m.citations?.length ?? 0) === 0
                          ? " uncited"
                          : ""
                      }`}
                    >
                      {sourcesFromActions(m.actions).length === 0 &&
                      (m.citations?.length ?? 0) === 0 ? null : (
                        <span className="flag cited">
                          Sourced{m.skill ? ` · ${m.skill}` : ""}
                        </span>
                      )}
                      <StructuredAnswer
                        message={m}
                        onOpenDocument={(id) => {
                          setOpenDocId(id);
                          setSection("documents");
                        }}
                      />
                      {m.browser_agent_offer && (
                        <div className="actions">
                          <button
                            type="button"
                            className="btn primary"
                            onClick={() => {
                              setBrowserAgentTask(m.browser_agent_offer!.task);
                              setBrowserAgentRunId(null);
                              setSection("browser-agent");
                            }}
                          >
                            Open in Browser Agent
                          </button>
                        </div>
                      )}
                      {m.browser_agent_run_id && (
                        <div className="actions">
                          <button
                            type="button"
                            className="btn primary"
                            onClick={() => {
                              setBrowserAgentRunId(m.browser_agent_run_id ?? null);
                              setSection("browser-agent");
                            }}
                          >
                            Open Browser Agent run #{m.browser_agent_run_id}
                          </button>
                        </div>
                      )}
                      {/* Lane A (10.1): measured reply timing. */}
                      {m.timing && (
                        <p className="reply-timing">{m.timing}</p>
                      )}
                      {/* Part E spec 8/20: the failure card — what
                          happened, what is safe, Retry. */}
                      {m.failure && (
                        <FailureCard
                          failure={m.failure}
                          ollamaUrl={
                            health?.ollama_url ?? "http://localhost:11434"
                          }
                          models={installedModels}
                          currentModel={health?.model ?? ""}
                          onRetry={retryTurn}
                          onRetryWithModel={retryWithModel}
                          onEditPrompt={editPrompt}
                        />
                      )}
                      {/* Part E spec 18: the trace receipt — the live
                          lines above, collapsed once the turn is done.
                          A failed call gets a red tick + Retry. */}
                      {m.trace && m.trace.length > 0 && (
                        <details className="trace-receipt">
                          <summary>
                            Steps taken ({m.trace.length}) —{" "}
                            {
                              m.trace.filter((t) => t.status === "done")
                                .length
                            }{" "}
                            done
                            {m.trace.some((t) => t.status === "failed")
                              ? `, ${m.trace.filter((t) => t.status === "failed").length} failed`
                              : ""}
                          </summary>
                          {m.trace.map((t, j) => (
                            <p key={j} className={`trace-line ${t.status}`}>
                              {t.status === "done"
                                ? "✓ "
                                : t.status === "failed"
                                  ? "✗ "
                                  : "… "}
                              {t.label}
                              {t.status === "failed" && t.error
                                ? ` — ${t.error}`
                                : ""}
                              {t.status === "failed" && (
                                <button
                                  type="button"
                                  className="btn trace-retry"
                                  onClick={() => {
                                    const prompt = promptForMessage(i);
                                    if (prompt) retryTurn(prompt);
                                  }}
                                >
                                  Retry
                                </button>
                              )}
                            </p>
                          ))}
                        </details>
                      )}
                      {m.citations && m.citations.length > 0 && (
                        <div className="sources">
                          <div className="sources-title">
                            Sources — click a passage to open it
                          </div>
                          {m.citations.map((c) => (
                            <div key={c.passage_id} className="src-card">
                              <div className="src-head">
                                <b>{c.title}</b>
                                <span className="src-id">{c.passage_id}</span>
                              </div>
                              {openExcerpts[c.passage_id] ? (
                                <>
                                  <pre className="src-excerpt">
                                    {openExcerpts[c.passage_id]}
                                  </pre>
                                  <button
                                    className="src-btn"
                                    onClick={() => hideExcerpt(c.passage_id)}
                                  >
                                    Hide excerpt
                                  </button>
                                </>
                              ) : excerptMissing[c.passage_id] ? (
                                <p className="src-gone">
                                  Passage no longer available.
                                </p>
                              ) : (
                                <button
                                  className="src-btn"
                                  onClick={() => openExcerpt(c.passage_id)}
                                >
                                  Show excerpt
                                </button>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                      {m.missing_evidence && (
                        <p className="missing-note">
                          Selected documents mein nahi mila — no sources cited.
                        </p>
                      )}
                      {m.citations_invalid && m.citations_invalid.length > 0 && (
                        <p className="invalid-note">
                          {m.citations_invalid.length} reference(s) could not be
                          verified and were not attached.
                        </p>
                      )}
                    </div>
                  ),
                )}
                {running && (
                  <div className="running">
                    <div className="step">
                      <b>{running.stage_label || running.stage}</b>
                      {/* Lane A (1.1): the live streamed text — the
                          SSE stream first (fastest), the polled
                          partial_reply as fallback. The cursor marks
                          text that is still arriving. Part E G46: the
                          stream is a live region, so screen readers
                          hear the reply as it arrives. */}
                      {(liveText || running.partial_reply) && (
                        <p
                          style={{ marginTop: 8, whiteSpace: "pre-wrap" }}
                          aria-live="polite"
                          aria-atomic="false"
                          aria-label="Dot is replying"
                        >
                          {liveText || running.partial_reply}
                          <span className="live-cursor" aria-hidden="true">
                            ▍
                          </span>
                        </p>
                      )}
                      {/* Part E spec 18: the live tool-call trace —
                          one quiet line per call as it happens. The
                          polled run.tool_trace backs up the SSE. */}
                      {(liveTrace.length > 0 ||
                        (running.tool_trace?.length ?? 0) > 0) && (
                        <div
                          className="trace-live"
                          aria-label="Steps Dot is taking"
                        >
                          {(liveTrace.length > 0
                            ? liveTrace
                            : running.tool_trace ?? []
                          ).map((t, j) => (
                            <p key={j} className={`trace-line ${t.status}`}>
                              {t.status === "done"
                                ? "✓ "
                                : t.status === "failed"
                                  ? "✗ "
                                  : "… "}
                              {t.label}
                              {t.status === "failed" && t.error
                                ? ` — ${t.error}`
                                : ""}
                            </p>
                          ))}
                        </div>
                      )}
                      <small>
                        {running.status === "queued"
                          ? "Queued"
                          : "Working — the first answer can take a minute."}
                      </small>
                      <div className="bar" aria-hidden="true">
                        {RUN_STEPS.map((s, i) => (
                          <span
                            key={s}
                            className={
                              i < stepIndex(running.stage)
                                ? "done"
                                : i === stepIndex(running.stage)
                                  ? "now"
                                  : ""
                            }
                          />
                        ))}
                      </div>
                    </div>
                    <button type="button" className="stop" onClick={stop}>
                      Stop
                    </button>
                  </div>
                )}
              </div>
            </div>
            <div className="composer-wrap">
              <div className="composer">
                {pendingFile && (
                  <span className="chip">
                    {pendingFile} — added to Documents
                    <button
                      type="button"
                      onClick={() => setPendingFile("")}
                      aria-label="Dismiss uploaded file"
                    >
                      ✕
                    </button>
                  </span>
                )}
                {ollamaDown && (
                  <p className="error" role="alert">
                    Ollama reachable nahi — chat band hai. Ollama start
                    karo, phir try karo.
                  </p>
                )}
                {chat.length === 0 && !running && !ollamaDown && (
                  <div className="chat-suggestions">
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("Check unpaid invoices")}
                    >
                      Check unpaid invoices
                    </button>
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("Summarise my documents")}
                    >
                      Summarise my documents
                    </button>
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("What can you do?")}
                    >
                      What can you do?
                    </button>
                  </div>
                )}
                <div className="input-row">
                  <textarea
                    ref={composerRef}
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        send();
                      }
                    }}
                    placeholder={
                      ollamaDown
                        ? "Ollama reachable nahi — chat band hai"
                        : "Ask Dot anything…"
                    }
                    rows={1}
                    aria-label="Ask Dot"
                    disabled={ollamaDown}
                  />
                  <button
                    type="button"
                    className="send"
                    onClick={() => send()}
                    disabled={
                      !input.trim() || sending || !!running || ollamaDown
                    }
                  >
                    Send
                  </button>
                </div>
                {/* Lane A (3.7): context meter — real usage of this
                    conversation against the window, from the server.
                    Part E G25: exact counts (real Qwen tokenizer)
                    show as a plain number; estimates show ≈. Over 85%
                    the bar turns amber: older turns are being
                    summarised, so the chat never hits a hard
                    "memory full". */}
                {ctxUsage && conversationId && (
                  <div
                    className="ctx-meter"
                    title={
                      ctxUsage.truncated
                        ? `${ctxUsage.dropped_messages} older message(s) summarised to fit the window`
                        : "Everything in this chat fits the window"
                    }
                  >
                    <div className="ctx-bar" aria-hidden="true">
                      <span
                        className={ctxUsage.percent > 85 ? "warn" : ""}
                        style={{ width: `${Math.min(100, ctxUsage.percent)}%` }}
                      />
                    </div>
                    <span className="ctx-text">
                      {ctxUsage.exact ? "" : "≈ "}
                      {ctxUsage.used_tokens_est.toLocaleString()} /{" "}
                      {ctxUsage.limit_tokens.toLocaleString()} tokens
                      {ctxUsage.truncated &&
                        ` · ${ctxUsage.dropped_messages} older summarised`}
                    </span>
                  </div>
                )}
                <p className="hint">
                  Files upload as Documents (.txt/.md) — Dot can cite them.
                  Read-aloud and push-to-talk live in the Voice section.
                </p>
                <div className="actions">
                  <button
                    type="button"
                    className="chat-clear"
                    onClick={clearChat}
                    disabled={chat.length === 0 || !!running || sending}
                    title="Clear this chat"
                  >
                    Clear
                  </button>
                </div>
              </div>
            </div>
          </>
        ) : section === "documents" ? (
          <DocumentsPane
            onError={setError}
            openDocId={openDocId}
            onOpenHandled={() => setOpenDocId(null)}
          />
        ) : section === "memory" ? (
          <MemoryPane />
        ) : section === "notes" ? (
          <NotesPane />
        ) : section === "devices" ? (
          <DevicesPane />
        ) : section === "browser-agent" ? (
          <BrowserAgentPane
            approvals={approvals}
            onApprove={handleApprove}
            onReject={handleReject}
            onUndo={handleUndo}
            initialTask={browserAgentTask}
            initialRunId={browserAgentRunId}
            onTaskConsumed={() => setBrowserAgentTask("")}
          />
        ) : section === "approvals" ? (
          <div className="section">
            <ApprovalsPane
              approvals={approvals}
              loading={approvalsLoading}
              onApprove={handleApprove}
              onReject={handleReject}
              onUndo={handleUndo}
            />
          </div>
        ) : section === "tasks" ? (
          <div className="section">
            <ScheduledTasksPane
              tasks={tasks}
              loading={tasksLoading}
              onCreate={handleTaskCreate}
              onToggle={handleTaskToggle}
              onDelete={handleTaskDelete}
              onRunNow={handleTaskRunNow}
            />
          </div>
        ) : section === "studio" ? (
          <div className="section">
            <StudioPane />
          </div>
        ) : section === "skills" ? (
          <div className="section">
            <SkillsPane />
          </div>
        ) : section === "inbox" ? (
          <div className="section">
            <DropInboxPane />
          </div>
        ) : section === "vault" ? (
          <div className="section">
            <VaultPane />
          </div>
        ) : section === "voice" ? (
          <div className="section">
            <VoicePane />
          </div>
        ) : section === "sources" ? (
          <div className="section">
            <CitedSourcesPane />
          </div>
        ) : section === "profile" ? (
          <div className="section">
            <ProfilePane
              onSaved={(ownerName) => {
                setOwnerName(ownerName);
                api.health().then(setHealth).catch(() => undefined);
              }}
            />
          </div>
        ) : null}

        {firstWaiting && section === "chat" && (
          <div className="approval-dock">
            <ApprovalCard
              approval={firstWaiting}
              onApprove={(credentialAuthorized) =>
                handleApprove(firstWaiting.id, credentialAuthorized, true)
              }
              onReject={() => handleReject(firstWaiting.id)}
              onUndo={() => handleUndo(firstWaiting.id)}
              browserAgentRunId={
                firstWaiting.run_id?.startsWith("browser-agent-")
                  ? Number(firstWaiting.run_id.replace("browser-agent-", "")) || null
                  : null
              }
              onSaveSecret={handleSaveSecret}
            />
          </div>
        )}
      </div>
      </ErrorBoundary>
      {activityOpen && (
        <Inspector
          audit={audit}
          approvalsPending={approvalsPending}
          onClose={() => setActivityOpen(false)}
        />
      )}
    </div>
  );
}
