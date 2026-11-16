import { useCallback, useEffect, useState } from "react";
import {
  api,
  type DocumentMatch,
  type DocumentRow,
} from "../api/client";

/** Documents — the document store.
 *
 * Managed documents are created here and live in the app's data folder.
 * Registered documents point at an existing file on the machine — the
 * app reads them but never deletes them. */
export default function DocumentsPane() {
  const [docs, setDocs] = useState<(DocumentRow | DocumentMatch)[]>([]);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<DocumentRow | null>(null);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [regTitle, setRegTitle] = useState("");
  const [regPath, setRegPath] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(
    (q?: string) => {
      api.documents
        .list(q || undefined)
        .then((d) => setDocs(d.documents))
        .catch((e) => setError(String(e)));
    },
    [],
  );

  useEffect(() => refresh(), [refresh]);

  async function add() {
    if (!title.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.documents.create(title.trim(), content);
      if (!r.ok) setError(r.error || "Could not save the document.");
      else {
        setTitle("");
        setContent("");
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function register() {
    if (!regTitle.trim() || !regPath.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.documents.register(regTitle.trim(), regPath.trim());
      if (!r.ok) setError(r.error || "Could not register the file.");
      else {
        setRegTitle("");
        setRegPath("");
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function openDoc(id: number) {
    setError("");
    try {
      const r = await api.documents.get(id);
      setView(r.document);
    } catch (e) {
      setError(String(e));
    }
  }

  async function remove(id: number) {
    setError("");
    try {
      const r = await api.documents.remove(id);
      if (!r.ok) setError(r.error || "Could not delete.");
      else {
        if (view && view.id === id) setView(null);
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    }
  }

  function search() {
    refresh(query.trim() || undefined);
  }

  return (
    <div className="pane">
      <h2>Documents</h2>
      <p className="hint">
        Documents ORA dot can summarize, draft, and compare. Search finds
        titles and content.
      </p>
      {error && <p className="error">{error}</p>}
      <div className="form row">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && search()}
          placeholder="Search documents…"
        />
        <button onClick={search}>Search</button>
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
          placeholder="New document title"
        />
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          placeholder="Document text…"
          rows={3}
        />
        <button onClick={add} disabled={busy || !title.trim()}>
          Save document
        </button>
      </div>
      <div className="form">
        <input
          value={regTitle}
          onChange={(e) => setRegTitle(e.target.value)}
          placeholder="Register a file — title"
        />
        <input
          value={regPath}
          onChange={(e) => setRegPath(e.target.value)}
          placeholder="File path — e.g. /home/user/report.md"
        />
        <button
          onClick={register}
          disabled={busy || !regTitle.trim() || !regPath.trim()}
        >
          Register file
        </button>
      </div>
      {docs.length === 0 && <p className="hint">No documents yet.</p>}
      {docs.map((d) => (
        <div key={d.id} className="card">
          <b>{d.title}</b>
          <span className="skill-tag">
            {"managed" in d && d.managed ? "managed" : "registered"}
          </span>
          {"snippet" in d && d.snippet !== d.title && (
            <pre className="snippet">{d.snippet}</pre>
          )}
          <span className="target">{d.path}</span>
          <div className="row">
            <button onClick={() => openDoc(d.id)}>Open</button>
            <button className="danger" onClick={() => remove(d.id)}>
              Delete
            </button>
          </div>
        </div>
      ))}
      {view && (
        <div className="card">
          <b>{view.title}</b>
          <span className="target">{view.path}</span>
          <pre className="doc-content">{view.content || "(empty)"}</pre>
          <div className="row">
            <button className="ghost" onClick={() => setView(null)}>
              Close
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
