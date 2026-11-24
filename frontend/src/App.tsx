import { useEffect, useRef, useState } from "react";
import {
  api,
  type AuditEvent,
  type ChatMessage,
  type ChatRun,
  type Health,
  type SetupStatus,
  type Skill,
} from "./api/client";
import DevicesPane from "./components/DevicesPane";
import DocumentsPane from "./components/DocumentsPane";
import MemoryPane from "./components/MemoryPane";
import NotesPane from "./components/NotesPane";

type Tab = "chat" | "memory" | "documents" | "notes" | "devices";

const TABS: { id: Tab; label: string }[] = [
  { id: "chat", label: "Chat" },
  { id: "memory", label: "Memory" },
  { id: "documents", label: "Documents" },
  { id: "notes", label: "Notes" },
  { id: "devices", label: "Devices" },
];

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [setup, setSetup] = useState<SetupStatus | null>(null);
  const [ownerName, setOwnerName] = useState("");
  const [ownerModel, setOwnerModel] = useState("qwen3:8b");
  const [setupError, setSetupError] = useState("");
  const [setupBusy, setSetupBusy] = useState(false);
  const [tab, setTab] = useState<Tab>("chat");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  // P2: excerpts opened from a citation card, keyed by passage ID.
  const [openExcerpts, setOpenExcerpts] = useState<Record<string, string>>({});
  const [excerptMissing, setExcerptMissing] = useState<Record<string, boolean>>({});
  const [selectedSkill, setSelectedSkill] = useState("");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  // P1: the active run, its real stage, and whether a stop is in flight.
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [runStage, setRunStage] = useState("");
  const [stopping, setStopping] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.setup.status().then(setSetup).catch(() => setSetup(null));
    api.health().then(setHealth).catch(() => setHealth(null));
    api.skills().then((d) => setSkills(d.skills)).catch(() => undefined);
    const t = setInterval(() => {
      api.audit(50).then((d) => setAudit(d.events)).catch(() => undefined);
    }, 3000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // Poll one run until it reaches a terminal state. The stage shown
  // is the run's real stage — never a fake progress percentage.
  async function pollRun(runId: string): Promise<ChatRun> {
    for (;;) {
      const run = await api.chatRun(runId);
      setRunStage(run.stage_label);
      if (
        run.status === "done" ||
        run.status === "cancelled" ||
        run.status === "error"
      ) {
        return run;
      }
      await new Promise((r) => setTimeout(r, 400));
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
    if (!text || busy) return;
    setInput("");
    setBusy(true);
    setStopping(false);
    setMessages((m) => [...m, { role: "user", content: text }]);
    try {
      const started = await api.chatStart(
        text,
        conversationId,
        selectedSkill || undefined,
      );
      setConversationId(started.conversation_id);
      setActiveRunId(started.run_id);
      setRunStage(started.stage_label);
      const run = await pollRun(started.run_id);
      if (run.status === "done" && run.result) {
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            content: run.result?.reply ?? "",
            skill: run.result?.skill,
            structured: run.result?.structured,
            citations: run.result?.citations ?? [],
            citations_invalid: run.result?.citations_invalid ?? [],
            missing_evidence: run.result?.missing_evidence ?? false,
          },
        ]);
      } else if (run.status === "cancelled") {
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            content: "Cancelled — this answer was stopped before it finished.",
          },
        ]);
      } else if (run.status === "error") {
        setMessages((m) => [
          ...m,
          { role: "assistant", content: `Error: ${run.error || "chat run failed"}` },
        ]);
      }
      const d = await api.audit(50);
      setAudit(d.events);
    } catch (e) {
      setMessages((m) => [
        ...m,
        { role: "assistant", content: `Error: ${String(e)}` },
      ]);
    } finally {
      setBusy(false);
      setActiveRunId(null);
      setRunStage("");
      setStopping(false);
    }
  }

  // Stop only this run. Safe to click twice — the second stop is a
  // no-op on the server and reports the run's real state.
  async function stopRun() {
    if (!activeRunId || stopping) return;
    setStopping(true);
    try {
      await api.chatStop(activeRunId);
    } catch {
      // The poll loop surfaces the terminal state either way.
    }
  }

  async function completeSetup() {
    const name = ownerName.trim();
    const model = ownerModel.trim() || "qwen3:8b";
    if (!name || setupBusy) return;
    setSetupBusy(true);
    setSetupError("");
    try {
      const r = await api.setup.createOwner(name, model);
      if (!r.ok) {
        setSetupError(r.error || "Could not finish setup.");
      } else {
        setSetup({ setup_done: true, owner: r.owner ?? null });
        api.health().then(setHealth).catch(() => undefined);
      }
    } catch (e) {
      setSetupError(String(e));
    } finally {
      setSetupBusy(false);
    }
  }

  // First launch: the owner sets up the app before anything else.
  // This screen only ever appears on the desktop itself — owner
  // setup is refused over the tunnel or the local network.
  if (setup !== null && !setup.setup_done) {
    return (
      <div className="app">
        <div className="setup">
          <h1>Welcome to ORA dot</h1>
          <p className="hint">
            First launch — tell the app who its owner is. This stays on
            this computer and is never sent anywhere.
          </p>
          {setupError && <p className="error">{setupError}</p>}
          <div className="form">
            <input
              value={ownerName}
              onChange={(e) => setOwnerName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && completeSetup()}
              placeholder="Your name — e.g. Teji"
              autoFocus
            />
            <input
              value={ownerModel}
              onChange={(e) => setOwnerModel(e.target.value)}
              placeholder="Default model — e.g. qwen3:8b"
              title="The Ollama model ORA dot uses. It must be pulled in Ollama first."
            />
            <button onClick={completeSetup} disabled={setupBusy || !ownerName.trim()}>
              {setupBusy ? "Setting up…" : "Set up ORA dot"}
            </button>
          </div>
          <p className="hint">
            ORA dot works on its own — it runs commands and changes files
            when you ask. Everything it does is written in the audit log.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="app">
      <header>
        <h1>ORA dot</h1>
        <nav className="tabs">
          {TABS.map((t) => (
            <button
              key={t.id}
              className={tab === t.id ? "active" : ""}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </nav>
        <span className={health?.ollama_available ? "ok" : "bad"}>
          {health
            ? health.ollama_available
              ? `● model ${health.model} ready`
              : `● model ${health.model} not reachable`
            : "● checking…"}
        </span>
      </header>
      <main>
        {tab === "chat" && (
        <section className="chat">
          <div className="messages">
            {messages.length === 0 && (
              <p className="hint">
                Ask ORA dot anything. It works on its own — it can run
                commands and change files. Everything it does is written in
                the audit log on the right.
              </p>
            )}
            {messages.map((m, i) => (
              <div key={i} className={`msg ${m.role}`}>
                <b>{m.role === "user" ? "You" : "ORA dot"}</b>
                {m.skill && <span className="skill-tag">{m.skill}</span>}
                <pre>{m.content}</pre>
                {m.structured && (
                  <pre className="structured">
                    {JSON.stringify(m.structured, null, 2)}
                  </pre>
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
            ))}
            <div ref={bottomRef} />
          </div>
          {busy && runStage && (
            <p className="run-status">
              {runStage}…{" "}
              {stopping ? "Stopping…" : ""}
            </p>
          )}
          <div className="composer">
            <select
              value={selectedSkill}
              onChange={(e) => setSelectedSkill(e.target.value)}
              disabled={busy}
              title="Skill — Auto lets ORA dot pick one for your message"
            >
              <option value="">Auto</option>
              {skills.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                </option>
              ))}
            </select>
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && send()}
              placeholder="Type a message…"
              disabled={busy}
            />
            {busy ? (
              <button
                className="stop-btn"
                onClick={stopRun}
                disabled={!activeRunId || stopping}
                title="Stop this answer — nothing else stops"
              >
                {stopping ? "Stopping…" : "Stop"}
              </button>
            ) : (
              <button onClick={send} disabled={!input.trim()}>
                Send
              </button>
            )}
          </div>
        </section>
        )}
        {tab === "memory" && (
          <section className="tab-pane">
            <MemoryPane />
          </section>
        )}
        {tab === "documents" && (
          <section className="tab-pane">
            <DocumentsPane />
          </section>
        )}
        {tab === "notes" && (
          <section className="tab-pane">
            <NotesPane />
          </section>
        )}
        {tab === "devices" && (
          <section className="tab-pane">
            <DevicesPane />
          </section>
        )}
        <aside className="audit">
          <h2>Audit log — every action</h2>
          {audit.length === 0 && <p className="hint">No actions yet.</p>}
          {audit.map((e) => (
            <div key={e.id} className="event">
              <span className={`badge ${e.status}`}>{e.status}</span>
              <b>
                {e.kind}/{e.action}
              </b>
              <span className="target">{e.target}</span>
              <span className="time">
                {new Date(e.ts).toLocaleTimeString()} · {e.duration_ms}ms
              </span>
              {e.detail && <pre className="detail">{e.detail}</pre>}
            </div>
          ))}
        </aside>
      </main>
    </div>
  );
}
