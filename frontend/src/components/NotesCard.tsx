import { useCallback, useEffect, useRef, useState } from "react";
import { api, type NoteMatch, type NoteRow } from "../api/client";
import CardShell from "./CardShell";

/** Notes as a chat card: the list, a search box, open one to read it,
 * and add a new note. The search word is saved on the card, so a
 * reload shows the same search. Note text is shown as text, never
 * HTML. Editing and deleting stay in the full Notes page. */
export default function NotesCard({
  initialQuery = "",
  onStateChange,
}: {
  initialQuery?: string;
  onStateChange?: (patch: { q: string }) => void;
}) {
  const [notes, setNotes] = useState<(NoteRow | NoteMatch)[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [q, setQ] = useState(initialQuery);
  const [open, setOpen] = useState<NoteRow | null>(null);
  const [note, setNote] = useState("");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const busy = useRef(false);

  const load = useCallback((query: string) => {
    api.notes
      .list(query || undefined)
      .then((d) => {
        setNotes(d.notes);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(() => load(initialQuery), [load, initialQuery]);

  function search() {
    const query = q.trim();
    onStateChange?.({ q: query });
    load(query);
  }

  async function show(id: number) {
    try {
      const r = await api.notes.get(id);
      setOpen(r.note);
    } catch {
      setNote("Could not open that note.");
    }
  }

  async function add() {
    if (busy.current) return;
    if (!title.trim()) {
      setNote("Give the note a title first.");
      return;
    }
    busy.current = true;
    setNote("");
    try {
      const r = await api.notes.create(title.trim(), body, "");
      if (!r.ok) {
        setNote("Could not add the note.");
      } else {
        setTitle("");
        setBody("");
        load(q.trim());
      }
    } catch {
      setNote("Could not add the note. Try again.");
    } finally {
      busy.current = false;
    }
  }

  const empty = state === "ready" && notes.length === 0;
  return (
    <CardShell
      title="Notes"
      line="Your notes. Search, read one, or add a new note."
      source="Notes (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load notes."
      emptyText="No notes yet."
      onRetry={() => {
        setState("loading");
        load(q.trim());
      }}
    >
      <label>
        Search notes
        <input
          type="text"
          value={q}
          maxLength={100}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") search();
          }}
        />
      </label>
      <button type="button" className="btn" onClick={search}>
        Search
      </button>
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
      {notes.length > 0 && (
        <ul>
          {notes.map((n) => (
            <li key={n.id}>
              <button
                type="button"
                className="btn"
                aria-label={`Open ${n.title}`}
                onClick={() => void show(n.id)}
              >
                {n.title}
              </button>
              {"snippet" in n && n.snippet && <div>{n.snippet}</div>}
            </li>
          ))}
        </ul>
      )}
      {open && (
        <div>
          <strong>{open.title}</strong>
          <div style={{ whiteSpace: "pre-wrap" }}>{open.body}</div>
        </div>
      )}
      <label>
        Title
        <input type="text" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Note
        <textarea value={body} maxLength={20000} onChange={(e) => setBody(e.target.value)} />
      </label>
      <button type="button" className="btn" onClick={() => void add()}>
        Add note
      </button>
    </CardShell>
  );
}
