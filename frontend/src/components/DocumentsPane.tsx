import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type DocumentMatch,
  type DocumentRow,
} from "../api/client";

interface LocalLink {
  id: number;
  label: string;
  url: string;
}

/** Documents & Links — LIVE for documents, PLANNED for links.
 *
 * Managed documents are created here and live in the app's data folder.
 * Registered documents point at an existing file on the machine — the
 * app reads them but never deletes them.
 *
 * Upload accepts .txt and .md only (that is what the backend stores
 * today), by button or by drag-and-drop onto the panel. Links are a
 * design preview: they live only in this browser session and are not
 * read by Dot yet. */
export default function DocumentsPane({
  onError,
  openDocId,
  onOpenHandled,
}: {
  onError?: (message: string) => void;
  openDocId?: number | null;
  onOpenHandled?: () => void;
}) {
  const [docs, setDocs] = useState<(DocumentRow | DocumentMatch)[]>([]);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<DocumentRow | null>(null);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [regTitle, setRegTitle] = useState("");
  const [regPath, setRegPath] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [fileName, setFileName] = useState("");
  const [dragging, setDragging] = useState(false);
  const [links, setLinks] = useState<LocalLink[]>([]);
  const [linkLabel, setLinkLabel] = useState("");
  const [linkUrl, setLinkUrl] = useState("");
  const [nextLinkId, setNextLinkId] = useState(1);
  const dragDepth = useRef(0);

  const refresh = useCallback(
    (q?: string) => {
      api.documents
        .list(q || undefined)
        .then((d) => setDocs(d.documents))
        .catch((e) => {
          setError(String(e));
          onError?.(String(e));
        });
    },
    [onError],
  );

  useEffect(() => refresh(), [refresh]);

  async function openDoc(id: number) {
    setError("");
    try {
      const r = await api.documents.get(id);
      setView(r.document);
    } catch (e) {
      setError(String(e));
    }
  }

  // Open a document from a Chat source card ("Document kholo").
  useEffect(() => {
    if (openDocId) {
      openDoc(openDocId);
      onOpenHandled?.();
    }
    // openDoc is stable enough for this one-shot effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openDocId]);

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

  function isTextFile(f: File) {
    return /\.txt$/i.test(f.name) || /\.md$/i.test(f.name);
  }

  async function uploadFile(f: File) {
    if (!isTextFile(f)) {
      setError(`Only .txt and .md files can be uploaded. “${f.name}” was not uploaded.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const text = await f.text();
      const docTitle = f.name.replace(/\.(txt|md)$/i, "") || f.name;
      const r = await api.documents.create(docTitle, text);
      if (!r.ok) setError(r.error || "Could not save the document.");
      else {
        setFileName(f.name);
        refresh(query || undefined);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  function onDrop(e: React.DragEvent) {
    e.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    const f = e.dataTransfer.files?.[0];
    if (f) uploadFile(f);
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

  function addLink() {
    const url = linkUrl.trim();
    if (!url) return;
    let safe = url;
    if (!/^https?:\/\//i.test(safe)) safe = `https://${safe}`;
    setLinks((l) => [
      ...l,
      { id: nextLinkId, label: linkLabel.trim() || safe, url: safe },
    ]);
    setNextLinkId((n) => n + 1);
    setLinkLabel("");
    setLinkUrl("");
  }

  function search() {
    refresh(query.trim() || undefined);
  }

  return (
    <div
      className={`pane dropzone${dragging ? " dragging" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        dragDepth.current += 1;
        setDragging(true);
      }}
      onDragLeave={() => {
        dragDepth.current = Math.max(0, dragDepth.current - 1);
        if (dragDepth.current === 0) setDragging(false);
      }}
      onDrop={onDrop}
    >
      <h2>Documents &amp; Links</h2>
      <p className="hint">
        Documents ORA dot can summarize, draft, and compare. Search finds
        titles and content. Drop a .txt or .md file anywhere on this panel
        to upload it.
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
        <label style={{ fontSize: 14, fontWeight: 600 }}>
          Upload a document (.txt / .md only)
        </label>
        <input
          type="file"
          accept=".txt,.md"
          disabled={busy}
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) uploadFile(f);
            e.target.value = "";
          }}
        />
        {fileName && (
          <span className="chip">
            {fileName} — uploaded
            <button type="button" onClick={() => setFileName("")} aria-label="Clear uploaded file">
              ✕
            </button>
          </span>
        )}
        <span className="hint">
          Or drag a .txt / .md file onto this panel. Other file types are
          not stored yet.
        </span>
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

      <h2 style={{ marginTop: 28 }}>Links</h2>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Links are not read by Dot yet.
        Links added here live only in this browser session.
      </div>
      <div className="form">
        <input
          value={linkLabel}
          onChange={(e) => setLinkLabel(e.target.value)}
          placeholder="Link name — e.g. Proposal PDF"
        />
        <input
          value={linkUrl}
          onChange={(e) => setLinkUrl(e.target.value)}
          placeholder="https://…"
        />
        <button onClick={addLink} disabled={!linkUrl.trim()}>
          Add link
        </button>
      </div>
      {links.length === 0 && <p className="hint">No links added yet.</p>}
      {links.map((l) => (
        <div key={l.id} className="card">
          <b>{l.label}</b>
          <span className="target">{l.url}</span>
          <div className="row">
            <a href={l.url} target="_blank" rel="noreferrer">
              Open link
            </a>
            <button
              className="danger"
              onClick={() => setLinks((all) => all.filter((x) => x.id !== l.id))}
            >
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
