import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Approval,
  type AuditEvent,
  type ChatMessage,
  type ChatRun,
  type Health,
  type ScheduledTask,
  type Skill,
} from "./api/client";
import ActivityPanel from "./components/ActivityPanel";
import ApprovalCard from "./components/ApprovalCard";
import ApprovalsPane from "./components/ApprovalsPane";
import BrowserAgentPane from "./components/BrowserAgentPane";
import CitedSourcesPane from "./components/CitedSourcesPane";
import DevicesPane from "./components/DevicesPane";
import DocumentsPane from "./components/DocumentsPane";
import DropInboxPane from "./components/DropInboxPane";
import MemoryPane from "./components/MemoryPane";
import NotesPane from "./components/NotesPane";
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

/** ORA Dot — chat-first layout.
 *
 * Sidebar (14 sections) | centre (chat or a section) | Activity panel
 * (audit log, always open on desktop). Chat keeps the P1 run flow:
 * POST /api/chat returns at once, the reply arrives by polling, Stop
 * stops only that run. Answers show source cards built from what the
 * run actually read; an answer that read nothing is shown uncited.
 * Voice is honestly Coming Soon — the mic is disabled, nothing
 * pretends to listen. Approvals are real (Dot v2): a change shows an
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
  // Activity panel: open by default on desktop, closed by default
  // on small screens — at ~390px it is a fixed overlay that would
  // otherwise cover the whole chat on first load.
  const [activityOpen, setActivityOpen] = useState<boolean>(() =>
    typeof window === "undefined" ? true : window.innerWidth > 900,
  );
  const [sideOpen, setSideOpen] = useState(false);
  // Collapsible sidebar (desktop): persisted so the layout the user
  // picked survives a reload. No localStorage existed in the app
  // before this; the read/write are guarded so a blocked store
  // (private mode) just falls back to expanded.
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem("ora-dot.sidebar-collapsed") === "1";
    } catch {
      return false;
    }
  });
  const toggleSidebarCollapsed = useCallback(() => {
    setSidebarCollapsed((v) => {
      const next = !v;
      try {
        localStorage.setItem("ora-dot.sidebar-collapsed", next ? "1" : "0");
      } catch {
        // Storage unavailable — the toggle still works for this session.
      }
      return next;
    });
  }, []);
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
    const t = setInterval(() => {
      loadAudit();
      loadApprovals();
      loadTasks();
    }, 3000);
    return () => clearInterval(t);
  }, [loadAudit, loadApprovals, loadTasks]);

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
              },
            ]);
          } else if (s.status === "error") {
            setChat((c) => [
              ...c,
              { role: "assistant", content: `Error: ${s.error || "chat run failed"}` },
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

  async function handleApprove(id: number) {
    try {
      const res = await api.approvals.approve(id);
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
    if (!text || sending || running) return;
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
    if (id === "activity") {
      setActivityOpen(true);
    } else {
      setSection(id);
    }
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
  const firstWaiting = approvals.find(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  );
  const headerTitle =
    section === "profile"
      ? "Profile"
      : SECTIONS.find((s) => s.id === section)?.label ?? "Chat";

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
      className={`app${activityOpen ? "" : " activity-closed"}${sideOpen ? " side-open" : ""}${sidebarCollapsed ? " sidebar-collapsed" : ""}`}
    >
      <Sidebar
        section={section}
        onSelect={handleSelect}
        approvalsPending={approvalsPending}
        ownerName={ownerName}
        onOpenProfile={() => {
          setSection("profile");
          setSideOpen(false);
        }}
        collapsed={sidebarCollapsed}
        onToggleCollapse={toggleSidebarCollapsed}
      />
      {/* Mobile overlay scrim: tapping outside the open sidebar
          closes it. Shown only on small screens (see styles.css). */}
      {sideOpen && (
        <div
          className="scrim"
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
          <h1>{headerTitle}</h1>
          <div className="header-actions">
            <span className="model">
              <span className="pill-local">Local</span>
              {health ? `model ${health.model}` : "model …"}
            </span>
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
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        send();
                      }
                    }}
                    placeholder="Ask Dot…"
                    rows={1}
                    aria-label="Ask Dot"
                  />
                  <button
                    type="button"
                    className="mic"
                    disabled
                    title="Voice — Coming Soon"
                  >
                    Mic
                  </button>
                  <button
                    type="button"
                    className="send"
                    onClick={send}
                    disabled={!input.trim() || sending || !!running}
                  >
                    Send
                  </button>
                </div>
                <p className="hint">
                  Files upload as Documents (.txt/.md) — Dot can cite them.
                  Voice is Coming Soon.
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
            <VoicePane />
          </div>
        ) : section === "sources" ? (
          <div className="section">
            <CitedSourcesPane />
          </div>
        ) : section === "profile" ? (
          <div className="section">
            <div className="section-inner">
              <h2>Profile</h2>
              <div className="planned-note">
                <b>PLANNED — design preview.</b> Profile settings are not
                built yet. Nothing here is saved.
              </div>
              <div className="card">
                <b>{ownerName || "Owner name"}</b>
                <span className="target">
                  Model: {health ? health.model : "…"}
                </span>
                <span className="target">
                  Everything runs on this PC — nothing leaves it.
                </span>
              </div>
            </div>
          </div>
        ) : null}

        {firstWaiting && section === "chat" && (
          <div style={{ padding: "0 28px 18px" }}>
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
        <ActivityPanel
          audit={audit}
          approvalsPending={approvalsPending}
          onClose={() => setActivityOpen(false)}
        />
      )}
    </div>
  );
}
