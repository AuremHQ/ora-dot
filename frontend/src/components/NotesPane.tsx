import { useCallback, useEffect, useState } from "react";
import { api, type NoteRow } from "../api/client";

/** Notes — notes and project knowledge the skills can read and write.
 * Click a note to edit it; the form at the top adds a new one. */
export default function NotesPane() {
  const [notes, setNotes] = useState<NoteRow[]>([]);
  const [query, setQuery] = useState("");
  const [editId, setEditId] = useState<number | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [tags, setTags] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback((q?: string) => {
    api.notes
      .list(q || undefined)
      .then((d) => setNotes(d.notes as NoteRow[]))
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => refresh(), [refresh]);

  function startNew() {
    setEditId(null);
    setTitle("");
    setBody("");
    setTags("");
  }

  function startEdit(n: NoteRow) {
    setEditId(n.id);
    setTitle(n.title);
    setBody(n.body);
    setTags(n.tags);
  }

  async function save() {
    if (!title.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r =
        editId === null
          ? await api.notes.create(title.trim(), body, tags)
          : await api.notes.update(editId, title.trim(), body, tags);
      if (!r.ok) setError(r.error || "Could not save the note.");
      else {
        startNew();
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: number) {
    setError("");
    try {
      const r = await api.notes.remove(id);
      if (!r.ok) setError(r.error || "Could not delete.");
      else {
        if (editId === id) startNew();
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    }
  }

  return (
    <div className="pane">
      <h2>Notes</h2>
      <p className="hint">
        Notes and project knowledge. ORA dot reads these when it plans
        and organizes, and saves new ones when you ask it to.
      </p>
      {error && <p className="error">{error}</p>}
      <div className="form row">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && refresh(query.trim() || undefined)}
          placeholder="Search notes…"
        />
        <button onClick={() => refresh(query.trim() || undefined)}>Search</button>
        <button
          className="ghost"
          onClick={() => {
            setQuery("");
            refresh();
          }}
        >
          Show all
        </button>
      </div>
      <div className="form">
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={editId === null ? "New note title" : "Note title"}
        />
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          placeholder="Note text…"
          rows={3}
        />
        <input
          value={tags}
          onChange={(e) => setTags(e.target.value)}
          placeholder="Tags — comma-separated, e.g. home, project"
        />
        <div className="row">
          <button onClick={save} disabled={busy || !title.trim()}>
            {editId === null ? "Add note" : "Save changes"}
          </button>
          {editId !== null && (
            <button className="ghost" onClick={startNew}>
              Cancel
            </button>
          )}
        </div>
      </div>
      {notes.length === 0 && <p className="hint">No notes yet.</p>}
      {notes.map((n) => (
        <div key={n.id} className="card">
          <b>{n.title}</b>
          {n.tags && <span className="skill-tag">{n.tags}</span>}
          <pre>{n.body}</pre>
          <div className="row">
            <button onClick={() => startEdit(n)}>Edit</button>
            <button className="danger" onClick={() => remove(n.id)}>
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
