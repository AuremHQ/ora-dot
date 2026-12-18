// Chat history panel (Lane C — Dot v2 items 1.5, 1.8, 1.22).
//
// Past chats, full-text search, pin / archive / trash, and import —
// all inside the Chat view. No new sidebar section (the 14 stay),
// no composer change. The panel is a plain list on the paper chat
// window, not a card around the conversation.
//
// Rules it follows:
// - Older chats never vanish: trash is recoverable (Restore brings
//   it back); Delete forever needs the chat in trash first AND two
//   separate clicks — the button arms ("Really delete?") and only the
//   second click deletes.
// - Import never runs silently: pick a .json export, Dot parses it
//   and shows exactly what will be imported (title + message count
//   per chat, ticked on by default), and only Confirm imports the
//   ticked chats. Nothing is written before Confirm.
// - Phase 1 (bot roster): botId shows only that bot's threads —
//   the history panel follows the roster. Search is not bot-filtered
//   (the search endpoint has no bot filter); the list below is.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type ConversationRow,
  type ImportPreview,
  type SearchMatch,
} from "../api/client";

type HistState = "active" | "pinned" | "archived" | "trash" | "all";

const STATES: { id: HistState; label: string }[] = [
  { id: "active", label: "All" },
  { id: "pinned", label: "Pinned" },
  { id: "archived", label: "Archived" },
  { id: "trash", label: "Trash" },
];

/** Render an FTS snippet safely: the hit is wrapped in [brackets] by
 * SQLite — split on them and mark the hit. The text is never injected
 * as HTML (it is the user's own chat text, and imported files can
 * hold anything). */
function Snippet({ text }: { text: string }) {
  const parts = text.split(/(\[[^\]]*\])/g);
  return (
    <span className="hist-snippet">
      {parts.map((p, i) =>
        p.startsWith("[") && p.endsWith("]") ? (
          <mark key={i}>{p.slice(1, -1)}</mark>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </span>
  );
}

export default function ChatHistoryPanel({
  openConversationId,
  botId,
  onOpenConversation,
  onNewChat,
  onClose,
}: {
  openConversationId: string | null;
  botId?: string | null;
  onOpenConversation: (id: string) => void;
  onNewChat: () => void;
  onClose: () => void;
}) {
  const [state, setState] = useState<HistState>("active");
  const [list, setList] = useState<ConversationRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchMatch[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [notice, setNotice] = useState("");
  const [deleteArm, setDeleteArm] = useState<string | null>(null);
  // Import: file -> preview (nothing written) -> confirm (writes).
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importText, setImportText] = useState("");
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [importBusy, setImportBusy] = useState(false);
  const [importDone, setImportDone] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  const loadList = useCallback(() => {
    setLoading(true);
    api.conversations
      .list(null, state, botId ?? undefined)
      .then((r) => {
        setList(r.conversations);
        setLoading(false);
      })
      .catch((e) => {
        setNotice(String(e));
        setLoading(false);
      });
  }, [state, botId]);

  useEffect(() => {
    loadList();
    // Reload when the open conversation changes too: branching opens
    // a new chat, and it must appear in this list at once.
  }, [loadList, openConversationId]);

  // Debounced search: 300 ms after the user stops typing.
  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setResults(null);
      return;
    }
    setSearching(true);
    const t = setTimeout(() => {
      api.conversations
        .search(q)
        .then((r) => {
          setResults(r.ok ? r.matches : []);
          if (!r.ok) setNotice(r.error || "Search failed.");
          setSearching(false);
        })
        .catch((e) => {
          setNotice(String(e));
          setSearching(false);
        });
    }, 300);
    return () => clearTimeout(t);
  }, [query]);

  async function flag(id: string, patch: { pinned?: boolean; archived?: boolean }) {
    try {
      const r = await api.conversations.patch(id, patch);
      if (!r.ok) {
        setNotice(r.error || "Could not update the chat.");
        return;
      }
      loadList();
    } catch (e) {
      setNotice(String(e));
    }
  }

  async function trash(id: string) {
    try {
      const r = await api.conversations.trash(id);
      if (!r.ok) setNotice(r.error || "Could not move the chat to trash.");
      else loadList();
    } catch (e) {
      setNotice(String(e));
    }
  }

  async function restore(id: string) {
    try {
      const r = await api.conversations.restore(id);
      if (!r.ok) setNotice(r.error || "Could not restore the chat.");
      else loadList();
    } catch (e) {
      setNotice(String(e));
    }
  }

  async function deleteForever(id: string, title: string) {
    // Two separate clicks: the first arms ("Really delete?"), the
    // second — a different click — deletes. The chat must already
    // be in trash; the server enforces that too.
    if (deleteArm !== id) {
      setDeleteArm(id);
      setNotice(
        `“${title}” will be deleted forever — messages and all. Click “Really delete?” again to confirm.`,
      );
      return;
    }
    setDeleteArm(null);
    try {
      const r = await api.conversations.remove(id, true, true);
      if (!r.ok) setNotice(r.error || "Could not delete the chat.");
      else {
        setNotice(`Deleted “${title}” forever.`);
        loadList();
      }
    } catch (e) {
      setNotice(String(e));
    }
  }

  async function pickImportFile(f: File) {
    setImportFile(f);
    setImportDone("");
    setPreview(null);
    setSelected([]);
    try {
      const text = await f.text();
      setImportText(text);
      setImportBusy(true);
      const p = await api.conversations.importPreview(f.name, text);
      setPreview(p);
      if (p.ok && p.conversations) {
        setSelected(p.conversations.map((_, i) => i));
      } else {
        setNotice(p.error || "Could not read that file.");
      }
    } catch (e) {
      setNotice(String(e));
    } finally {
      setImportBusy(false);
    }
  }

  async function confirmImport() {
    if (!importFile || !preview?.ok || selected.length === 0) return;
    setImportBusy(true);
    setNotice("");
    try {
      const r = await api.conversations.importConfirm(
        importFile.name,
        importText,
        selected,
      );
      if (!r.ok) {
        setNotice(r.error || "Import failed.");
        return;
      }
      setImportDone(
        `Imported ${r.imported} chat(s), ${r.messages} message(s) — they are in All chats now.`,
      );
      setPreview(null);
      setImportFile(null);
      setImportText("");
      setSelected([]);
      loadList();
    } catch (e) {
      setNotice(String(e));
    } finally {
      setImportBusy(false);
    }
  }

  return (
    <div className="hist-panel">
      <div className="hist-head">
        <button
          type="button"
          className="btn btn-sm back-btn"
          onClick={onClose}
          aria-label="Back to chat"
          title="Back to chat"
        >
          ← Back to chat
        </button>
        <b>Past chats</b>
        <span className="hist-actions">
          <button type="button" className="btn btn-sm" onClick={onNewChat}>
            New chat
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => fileRef.current?.click()}
            disabled={importBusy}
          >
            Import chats
          </button>
          <input
            ref={fileRef}
            type="file"
            accept=".json,application/json"
            style={{ display: "none" }}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) pickImportFile(f);
              e.target.value = "";
            }}
          />
        </span>
      </div>
      <p className="hint">
        Search all your chats, pin the ones you keep coming back to, or
        bring in history from ChatGPT, Claude, or Gemini (Takeout
        MyActivity.json). Nothing is ever deleted silently — trash can
        always be restored.
      </p>
      <input
        className="hist-search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search all chats…"
        aria-label="Search all chats"
      />
      {notice && (
        <p className="hist-notice" role="status">
          {notice}
          <button type="button" onClick={() => setNotice("")} aria-label="Dismiss">
            ✕
          </button>
        </p>
      )}
      {importBusy && <p className="hint">Reading the file…</p>}
      {preview && preview.ok && preview.conversations && (
        <div className="import-preview">
          <b>
            {preview.format === "chatgpt"
              ? "ChatGPT export"
              : preview.format === "claude"
                ? "Claude export"
                : "Gemini export"}{" "}
            — {preview.conversations.length} chat(s),{" "}
            {preview.total_messages} message(s)
          </b>
          <p className="hint">
            Tick the chats to import. Nothing is imported until you press
            “Import selected”.
          </p>
          {preview.warnings?.map((w) => (
            <p key={w} className="hint">
              {w}
            </p>
          ))}
          <ul className="import-list">
            {preview.conversations.map((c, i) => (
              <li key={i}>
                <label>
                  <input
                    type="checkbox"
                    checked={selected.includes(i)}
                    onChange={(e) =>
                      setSelected((prev) =>
                        e.target.checked
                          ? [...prev, i]
                          : prev.filter((x) => x !== i),
                      )
                    }
                  />
                  <span>
                    <b>{c.title}</b> — {c.message_count} message(s)
                    <br />
                    <span className="hist-snippet">{c.first_message}</span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <div className="hist-actions">
            <button
              type="button"
              className="btn primary"
              onClick={confirmImport}
              disabled={importBusy || selected.length === 0}
            >
              Import selected ({selected.length})
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setPreview(null);
                setImportFile(null);
                setImportText("");
                setSelected([]);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {preview && !preview.ok && (
        <p className="error">{preview.error || "Could not read that file."}</p>
      )}
      {importDone && <p className="hist-notice">{importDone}</p>}
      {query.trim() ? (
        <div className="hist-results">
          {searching ? (
            <p className="hint">Searching…</p>
          ) : results && results.length === 0 ? (
            <p className="hint">No chats match “{query.trim()}”.</p>
          ) : (
            <ul className="hist-list">
              {results?.map((m, i) => (
                <li key={`${m.conversation_id}-${i}`}>
                  <button
                    type="button"
                    className="hist-row"
                    onClick={() => onOpenConversation(m.conversation_id)}
                  >
                    <span>
                      <b>{m.title}</b>{" "}
                      <span className="hist-role">{m.role}</span>
                      {m.field === "title" && (
                        <span className="hist-field">title match</span>
                      )}
                      <br />
                      <Snippet text={m.snippet} />
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <>
          <div className="hist-filters" role="tablist" aria-label="Chat lists">
            {STATES.map((s) => (
              <button
                key={s.id}
                type="button"
                className={state === s.id ? "hist-filter active" : "hist-filter"}
                onClick={() => setState(s.id)}
              >
                {s.label}
              </button>
            ))}
          </div>
          {loading ? (
            <p className="hint">Loading chats…</p>
          ) : list.length === 0 ? (
            <p className="hint">
              {state === "trash"
                ? "Trash is empty — nothing deleted."
                : state === "pinned"
                  ? "No pinned chats yet — pin one from All."
                  : state === "archived"
                    ? "No archived chats."
                    : "No chats yet — start one below."}
            </p>
          ) : (
            <ul className="hist-list">
              {list.map((c) => (
                <li
                  key={c.id}
                  className={openConversationId === c.id ? "hist-open" : ""}
                >
                  <button
                    type="button"
                    className="hist-row"
                    onClick={() => onOpenConversation(c.id)}
                    title="Open this chat"
                  >
                    <span>
                      <b>
                        {c.pinned ? "📌 " : ""}
                        {c.title || "Untitled"}
                      </b>
                      <br />
                      <span className="hist-meta">
                        {c.message_count} message(s)
                        {c.parent_id ? " · branched" : ""}
                      </span>
                    </span>
                  </button>
                  <span className="hist-row-actions">
                    {state !== "trash" && (
                      <>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            flag(c.id, { pinned: !c.pinned })
                          }
                          title={c.pinned ? "Unpin" : "Pin"}
                        >
                          {c.pinned ? "Unpin" : "Pin"}
                        </button>
                        {!c.archived && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => flag(c.id, { archived: true })}
                          >
                            Archive
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => trash(c.id)}
                        >
                          Trash
                        </button>
                      </>
                    )}
                    {state === "trash" && (
                      <>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => restore(c.id)}
                        >
                          Restore
                        </button>
                        <button
                          type="button"
                          className={
                            deleteArm === c.id
                              ? "btn btn-sm danger"
                              : "btn btn-sm"
                          }
                          onClick={() => deleteForever(c.id, c.title)}
                        >
                          {deleteArm === c.id
                            ? "Really delete?"
                            : "Delete forever"}
                        </button>
                      </>
                    )}
                    {c.archived && state !== "trash" && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => restore(c.id)}
                      >
                        Restore
                      </button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
