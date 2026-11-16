import { useCallback, useEffect, useState } from "react";
import { api, type MemoryItem } from "../api/client";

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

  const refresh = useCallback(() => {
    api.memory
      .list()
      .then((d) => setItems(d.memory))
      .catch((e) => setError(String(e)));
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
      {items.length === 0 && <p className="hint">No memory yet.</p>}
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
