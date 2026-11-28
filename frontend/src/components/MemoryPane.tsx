import { useCallback, useEffect, useRef, useState } from "react";
import { api, type MemoryItem } from "../api/client";
import EmptyState from "./EmptyState";

const KINDS = ["preference", "fact", "instruction", "project"];

/** Memory — what ORA dot remembers about the user.
 *
 * Only APPROVED items are used by the model. Items the model proposes
 * arrive as PROPOSED and wait here until the user approves or deletes
 * them. Items added here are approved straight away — adding them is
 * the user's say-so. */
export default function MemoryPane() {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [key, setKey] = useState("");
  const [kind, setKind] = useState(KINDS[0]);
  const [content, setContent] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Empty-state kinds (spec 9b): never "No memory" while loading,
  // and a failed load gets the error kind with Retry.
  const [loaded, setLoaded] = useState(false);
  const loadedRef = useRef(false);
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);

  const refresh = useCallback(() => {
    api.memory
      .list()
      .then((d) => {
        setItems(d.memory);
        if (d.memory.length > 0) setHadItems(true);
        setLoadError("");
        loadedRef.current = true;
        setLoaded(true);
      })
      .catch((e) => {
        if (!loadedRef.current) setLoadError(String(e));
        else setError(String(e));
      });
  }, []);

  useEffect(refresh, [refresh]);

  async function add() {
    if (!key.trim() || !content.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.memory.create(key.trim(), kind, content.trim(), true);
      if (!r.ok) {
        setError(r.error || "Could not save memory.");
      } else {
        setKey("");
        setContent("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function approve(id: number) {
    setError("");
    try {
      const r = await api.memory.approve(id);
      if (!r.ok) setError(r.error || "Could not approve.");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
  }

  async function remove(id: number) {
    setError("");
    try {
      const r = await api.memory.remove(id);
      if (!r.ok) setError(r.error || "Could not delete.");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
  }

  return (
    <div className="pane">
      <h2>Memory — what ORA dot remembers</h2>
      <p className="hint">
        Only approved items are used. Things ORA dot proposes wait here
        until you approve them. Nothing leaves this machine.
      </p>
      {error && <p className="error">{error}</p>}
      <div className="form">
        <input
          id="new-memory-key"
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="Key — e.g. preferred editor"
        />
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          {KINDS.map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          placeholder="What to remember…"
          rows={2}
        />
        <button onClick={add} disabled={busy || !key.trim() || !content.trim()}>
          Add memory
        </button>
      </div>
      {!loaded && !loadError && <p className="hint">Loading…</p>}
      {loadError && (
        <EmptyState
          kind="error"
          title="Couldn’t load memory."
          body={`The list failed to load (${loadError}). Nothing was forgotten — try again.`}
          onRetry={refresh}
        />
      )}
      {!loadError &&
        loaded &&
        items.length === 0 &&
        (hadItems ? (
          <EmptyState
            kind="cleared"
            title="No memory left."
            body="You deleted the last memory. Add a new one above."
            actionLabel="Add a memory"
            onAction={() => {
              document.getElementById("new-memory-key")?.focus();
            }}
          />
        ) : (
          <EmptyState
            kind="first-use"
            title="No memory yet."
            body="Add your first memory — only approved items are used, and things Dot proposes wait here until you approve them."
            actionLabel="Add your first memory"
            onAction={() => {
              document.getElementById("new-memory-key")?.focus();
            }}
          />
        ))}
      {items.map((m) => (
        <div key={m.id} className="card">
          <b>{m.key}</b>
          <span className="skill-tag">{m.kind}</span>
          <span className={`badge ${m.status === "approved" ? "ok" : "proposed"}`}>
            {m.status}
          </span>
          <pre>{m.content}</pre>
          <div className="row">
            {m.status === "proposed" && (
              <button onClick={() => approve(m.id)}>Approve</button>
            )}
            <button className="danger" onClick={() => remove(m.id)}>
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
