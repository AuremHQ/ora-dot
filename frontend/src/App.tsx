import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Approval,
  type AuditEvent,
  type ChatMessage,
  type ChatRun,
  type DesktopStatus,
  type Health,
  type ScheduledTask,
  type Skill,
} from "./api/client";
import ApprovalCard from "./components/ApprovalCard";
import ApprovalsPane from "./components/ApprovalsPane";
import BrowserAgentPane from "./components/BrowserAgentPane";
import CitedSourcesPane from "./components/CitedSourcesPane";
import CommandPalette, {
  type PaletteCommand,
} from "./components/CommandPalette";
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
  messageExportText,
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

function downloadText(filename: string, text: string) {
  const blob = new Blob([text], { type: "text/markdown" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Answer meta strip (compact UI): Sources · Actions · Memory ·
 * model · time, collapsible. Every value comes from the run itself
 * (actions it made, citations attached, client-side arrival time);
 * Memory says "updated" only when the run actually called remember. */
function AnswerMeta({
  message,
  model,
}: {
  message: ChatMessage;
  model?: string;
}) {
  const sources =
    sourcesFromActions(message.actions).length +
    (message.citations?.length ?? 0);
  const actions = message.actions?.length ?? 0;
  const memoryTouched = (message.actions ?? []).some(
    (a) => a.tool === "remember",
  );
  const time = message.received_at
    ? new Date(message.received_at).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      })
    : "";
  return (
    <details className="meta-strip">
      <summary>
        Sources {sources} · Actions {actions} · Memory{" "}
        {memoryTouched ? "updated" : "untouched"} · {model ?? "…"}
        {time ? ` · ${time}` : ""}
      </summary>
      <dl>
        <div>
          <dt>Sources</dt>
          <dd>{sources} — from what this run actually read</dd>
        </div>
        <div>
          <dt>Actions</dt>
          <dd>{actions} tool call(s)</dd>
        </div>
        <div>
          <dt>Memory</dt>
          <dd>
            {memoryTouched
              ? "Updated by this answer (the remember tool ran)."
              : "Not touched by this answer."}
          </dd>
        </div>
        <div>
          <dt>Model</dt>
          <dd>{model ?? "…"}</dd>
        </div>
        {message.skill && (
          <div>
            <dt>Skill</dt>
            <dd>{message.skill}</dd>
          </div>
        )}
        {time && (
          <div>
            <dt>Time</dt>
            <dd>{time}</dd>
          </div>
        )}
      </dl>
    </details>
  );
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
  const [error, setError] = useState("");
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [section, setSection] = useState<SectionId>("chat");
  // Inspector: open by default on desktop, closed by default on
  // small screens — below 768px it is a fixed overlay that would
  // otherwise cover the chat on first load (see styles.css).
  const [activityOpen, setActivityOpen] = useState<boolean>(() =>
    typeof window === "undefined" ? true : window.innerWidth >= 768,
  );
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
  const fileRef = useRef<HTMLInputElement | null>(null);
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
  // Desktop shell (v2 lane D): command palette, deep links
  // (?ask= / ?voice=1 / ?new=1), and the always-on-top pin. The pin
  // and the hotkeys live on the server (desktop-state.json); the
  // Windows tray companion polls them. `desktop` is null until the
  // first status answer — the pin button then says the companion is
  // not running instead of pretending it works.
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [desktop, setDesktop] = useState<DesktopStatus | null>(null);
  const [autoListen, setAutoListen] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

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

  const loadDesktop = useCallback(() => {
    api.desktop
      .status()
      .then(setDesktop)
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
    loadDesktop();
    const t = setInterval(() => {
      loadAudit();
      loadApprovals();
      loadTasks();
      loadInboxNew();
      loadDesktop();
    }, 3000);
    return () => clearInterval(t);
  }, [loadAudit, loadApprovals, loadTasks, loadInboxNew, loadDesktop]);

  // Deep links (tray companion, shell extension, dot://): consumed
  // once on load, then stripped from the URL so a reload does not
  // re-trigger them. ?ask= only PREFILLS the composer — nothing is
  // sent until the user presses Send. ?voice=1 opens the Voice pane
  // and starts push-to-talk through the existing browser speech
  // path; ?new=1 starts a fresh chat.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const ask = params.get("ask");
    const voice = params.get("voice");
    const fresh = params.get("new");
    if (!ask && !voice && !fresh) return;
    if (fresh) {
      setChat([]);
      setConversationId(null);
    }
    if (voice) {
      setSection("voice");
      setAutoListen(true);
    }
    if (ask) {
      setSection("chat");
      setInput(ask);
      window.setTimeout(() => composerRef.current?.focus(), 0);
    }
    window.history.replaceState({}, "", window.location.pathname);
  }, []);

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
          if (s.status === "done" && s.result?.reply) {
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
                received_at: new Date().toISOString(),
              },
            ]);
            if (s.result.conversation_id) {
              setConversationId(s.result.conversation_id);
            }
          } else if (s.status === "cancelled") {
            setChat((c) => [
              ...c,
              {
                role: "assistant",
                content: "Cancelled — this answer was stopped before it finished.",
                received_at: new Date().toISOString(),
              },
            ]);
          } else if (s.status === "error") {
            setChat((c) => [
              ...c,
              { role: "assistant", content: `Error: ${s.error || "chat run failed"}`,
                received_at: new Date().toISOString() },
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

  async function handleApprove(id: number, credentialAuthorized = false) {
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
      loadAudit();
    } catch (e) {
      setError(String(e));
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

  async function send() {
    const text = input.trim();
    if (!text || sending || running || ollamaDown) return;
    setChat((c) => [...c, { role: "user", content: text }]);
    setInput("");
    setSending(true);
    setError("");
    try {
      const r = await api.chatStart(text, conversationId, skillId || null);
      if (r.conversation_id) setConversationId(r.conversation_id);
      setRunning(r);
    } catch (e) {
      setError(String(e));
    } finally {
      setSending(false);
    }
  }

  async function stop() {
    if (!running) return;
    try {
      await api.chatStop(running.run_id);
    } catch (e) {
      setError(String(e));
    }
    setRunning(null);
  }

  // Clear the thread: messages go away and the empty state returns.
  // Disabled while a run is in progress (see the palette entry).
  function clearChat() {
    if (running || sending) return;
    setChat([]);
    setConversationId(null);
    setError("");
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

  function exportChat() {
    const lines = chat
      .map((m) =>
        m.role === "user" ? `You: ${m.content}` : `Dot: ${messageExportText(m)}`,
      )
      .join("\n\n");
    downloadText("ora-dot-chat.md", lines);
  }

  function exportMessage(m: ChatMessage) {
    downloadText("ora-dot-answer.md", messageExportText(m));
  }

  function handleSelect(id: SectionId) {
    setSection(id);
    setSideOpen(false);
  }

  function startVoice() {
    setSection("voice");
    setAutoListen(true);
  }

  // Always-on-top pin (v2 item 11.2): the state lives on the server
  // and the Windows tray companion applies it to the Dot browser
  // window. Saving still works when the companion is not running —
  // it applies the pin when it next starts — but the user is told
  // plainly instead of seeing a pin that does nothing.
  async function togglePin() {
    try {
      const next = !(desktop?.pinned ?? false);
      const r = await api.desktop.setPin(next);
      setDesktop(r);
      if (!r.companion_alive) {
        setError(
          "Pin saved, but the Windows tray companion is not running — " +
            "it starts with the launcher on your PC and applies the " +
            "pin then.",
        );
      }
    } catch (e) {
      setError(String(e));
    }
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

  // Keyboard shortcuts (v2 items 1.18/1.19). Ctrl/Cmd+K works even
  // while typing; the rest are ignored inside a field so they never
  // steal text. Alt+N new chat, Alt+V voice, Ctrl/Cmd+. stops a run.
  // The listener re-binds every render on purpose, so it always
  // closes over the current run/chat state.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const t = e.target as HTMLElement | null;
      const typing =
        !!t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.tagName === "SELECT" ||
          t.isContentEditable);
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
        return;
      }
      if (typing) return;
      if (e.altKey && !mod && e.key.toLowerCase() === "n") {
        e.preventDefault();
        clearChat();
        setSection("chat");
      } else if (e.altKey && !mod && e.key.toLowerCase() === "v") {
        e.preventDefault();
        startVoice();
      } else if (mod && e.key === ".") {
        e.preventDefault();
        stop();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // Command palette entries (v2 item 1.18). Only real commands are
  // listed — one that cannot run right now shows disabled with its
  // reason, never as a working entry.
  const paletteCommands: PaletteCommand[] = [
    {
      id: "new-chat",
      label: "New chat",
      hint: "Alt+N",
      group: "Chat",
      run: () => {
        clearChat();
        setSection("chat");
      },
    },
    {
      id: "clear-chat",
      label: "Clear this chat",
      group: "Chat",
      run: clearChat,
      disabled: chat.length === 0 || !!running || sending,
      disabledReason:
        chat.length === 0
          ? "Chat is already empty"
          : "Wait for the reply to finish",
    },
    {
      id: "stop",
      label: "Stop reply",
      hint: "Ctrl+.",
      group: "Chat",
      run: stop,
      disabled: !running,
      disabledReason: "No reply running",
    },
    {
      id: "voice-listen",
      label: "Voice — start listening",
      hint: "Alt+V",
      group: "Chat",
      run: startVoice,
    },
    ...SECTIONS.filter((s) => s.id !== "chat").map((s) => ({
      id: `go-${s.id}`,
      label: `Go to ${s.label}`,
      group: "Go to",
      run: () => handleSelect(s.id),
    })),
    {
      id: "toggle-theme",
      label:
        theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
      group: "View",
      run: () =>
        setTheme((t) => (t === "dark" ? "light" : "dark")),
    },
    {
      id: "toggle-sidebar",
      label: sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar",
      hint: "Ctrl+B",
      group: "View",
      run: toggleSidebar,
    },
    {
      id: "toggle-activity",
      label: activityOpen ? "Hide Activity" : "Show Activity",
      group: "View",
      run: () => setActivityOpen((v) => !v),
    },
    {
      id: "toggle-pin",
      label: desktop?.pinned
        ? "Unpin Dot window (always-on-top off)"
        : "Pin Dot window on top",
      group: "View",
      run: togglePin,
    },
  ];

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
        onToggleCollapse={toggleSidebar}
      />
      {sideOpen && (
        <div
          className="backdrop"
          onClick={() => setSideOpen(false)}
          aria-hidden="true"
        />
      )}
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
          <span className="topbar-brand">ORA Dot</span>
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
              {health ? `model ${health.model}` : "model …"}
            </span>
            <span className="model sched">
              {health
                ? `Scheduler: ${health.scheduler_enabled === false ? "OFF" : "ON"}`
                : "Scheduler: …"}
            </span>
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
              className="icon-btn"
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
              {theme === "dark" ? "☀" : "☾"}
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={() => setPaletteOpen(true)}
              title="Commands (Ctrl+K)"
              aria-label="Open command palette"
            >
              Commands
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={togglePin}
              title={
                desktop?.companion_alive
                  ? desktop.pinned
                    ? "Dot window is pinned on top — click to unpin"
                    : "Pin the Dot window on top"
                  : "Pin the Dot window on top (needs the Windows tray companion — it starts with the launcher on your PC)"
              }
              aria-label="Pin Dot window on top"
              aria-pressed={desktop?.pinned ?? false}
            >
              {desktop?.pinned ? "Pinned" : "Pin"}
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
            <div
              className={`thread dropzone${chatDragging ? " dragging" : ""}`}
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
                {chat.length === 0 && !running && (
                  <div className="empty">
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
                      (m.citations?.length ?? 0) === 0 ? (
                        <span className="flag none">
                          No sources — documents mein nahi mila
                        </span>
                      ) : (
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
                      <AnswerMeta
                        message={m}
                        model={health?.model}
                      />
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
                      <div className="actions">
                        <button
                          type="button"
                          className="btn"
                          onClick={() => exportMessage(m)}
                        >
                          Export this answer
                        </button>
                      </div>
                    </div>
                  ),
                )}
                {running && (
                  <div className="running">
                    <div className="step">
                      <b>{running.stage_label || running.stage}</b>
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
                <div className="input-row">
                  <button
                    type="button"
                    className="plus"
                    onClick={() => fileRef.current?.click()}
                    title="Upload a document (.txt / .md)"
                    aria-label="Upload a document"
                  >
                    +
                  </button>
                  <input
                    ref={fileRef}
                    type="file"
                    accept=".txt,.md"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) uploadChatFile(f);
                      e.target.value = "";
                    }}
                  />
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
                        : "Ask Dot…"
                    }
                    rows={1}
                    aria-label="Ask Dot"
                    disabled={ollamaDown}
                  />
                  <button
                    type="button"
                    className="mic"
                    disabled
                    title="Voice — see the Voice section"
                  >
                    Mic
                  </button>
                  <button
                    type="button"
                    className="send"
                    onClick={send}
                    disabled={
                      !input.trim() || sending || !!running || ollamaDown
                    }
                  >
                    Send
                  </button>
                </div>
                <p className="hint">
                  Files upload as Documents (.txt/.md) — Dot can cite them.
                  Read-aloud and push-to-talk live in the Voice section.
                </p>
                <div className="actions">
                  <button
                    type="button"
                    className="btn"
                    onClick={exportChat}
                    disabled={chat.length === 0}
                  >
                    Export chat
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
            <VoicePane
              autoListen={autoListen}
              onAutoListenDone={() => setAutoListen(false)}
            />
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
              onApprove={() => handleApprove(firstWaiting.id)}
              onReject={() => handleReject(firstWaiting.id)}
              onUndo={() => handleUndo(firstWaiting.id)}
            />
          </div>
        )}
      </div>
      {activityOpen && (
        <Inspector
          audit={audit}
          approvalsPending={approvalsPending}
          onClose={() => setActivityOpen(false)}
        />
      )}
      <CommandPalette
        open={paletteOpen}
        commands={paletteCommands}
        onClose={() => setPaletteOpen(false)}
        footerNote={
          desktop
            ? `Global hotkey ${desktop.hotkey} summons Dot from anywhere on your PC`
            : undefined
        }
      />
    </div>
  );
}
