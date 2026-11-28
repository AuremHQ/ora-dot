import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type DocumentMatch,
  type DocumentRow,
  type WatchedFolder,
  type WatchedScanResult,
} from "../api/client";
import EmptyState from "./EmptyState";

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
  // Empty-state kinds (spec 9b): the list is never called empty
  // while it is still loading, and a failed load never looks like a
  // true empty — it gets the error kind with Retry. `hadItems`
  // tells first-use apart from cleared: once this session has seen
  // a document, an empty list means the user cleared it.
  const [loaded, setLoaded] = useState(false);
  const loadedRef = useRef(false);
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);
  const [fileName, setFileName] = useState("");
  const [dragging, setDragging] = useState(false);
  const [links, setLinks] = useState<LocalLink[]>([]);
  const [linkLabel, setLinkLabel] = useState("");
  const [linkUrl, setLinkUrl] = useState("");
  const [nextLinkId, setNextLinkId] = useState(1);
  const dragDepth = useRef(0);
  // Lane K (6.3): watched folders — a folder becomes a knowledge
  // base; new .txt/.md files in it get indexed on scan.
  const [watched, setWatched] = useState<WatchedFolder[]>([]);
  const [watchFolder, setWatchFolder] = useState("");
  const [watchNote, setWatchNote] = useState("");
  const [watchBusy, setWatchBusy] = useState(false);

  const refreshWatched = useCallback(() => {
    api.watchedFolders
      .list()
      .then((d) => setWatched(d.folders))
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => refreshWatched(), [refreshWatched]);

  async function addWatched() {
    const folder = watchFolder.trim();
    if (!folder || watchBusy) return;
    setWatchBusy(true);
    setWatchNote("");
    try {
      const r = await api.watchedFolders.add(folder);
      if (!r.ok) setWatchNote(r.error || "Could not watch that folder.");
      else {
        setWatchFolder("");
        setWatchNote(r.note || `Watching ${folder}. Scan it to index its files.`);
        refreshWatched();
      }
    } catch (e) {
      setWatchNote(String(e));
    } finally {
      setWatchBusy(false);
    }
  }

  function describeScan(r: WatchedScanResult): string {
    if (!r.ok) return r.error || "Scan failed.";
    const added = r.added || [];
    return (
      `Indexed ${added.length} new file(s)` +
      (added.length ? `: ${added.join(", ")}` : "") +
      ` · ${r.already ?? 0} already indexed` +
      ((r.errors || []).length
        ? ` · ${r.errors!.length} error(s): ` +
          r.errors!.map((e) => `${e.path} — ${e.error}`).join("; ")
        : "")
    );
  }

  async function scanWatched(id: number) {
    if (watchBusy) return;
    setWatchBusy(true);
    setWatchNote("");
    try {
      const r = await api.watchedFolders.scan(id);
      setWatchNote(describeScan(r));
      refresh(query || undefined);
    } catch (e) {
      setWatchNote(String(e));
    } finally {
      setWatchBusy(false);
    }
  }

  async function scanAllWatched() {
    if (watchBusy) return;
    setWatchBusy(true);
    setWatchNote("");
    try {
      const r = await api.watchedFolders.scanAll();
      setWatchNote(
        r.ok
          ? `Scanned all watched folders — ${r.added ?? 0} new file(s) indexed.`
          : "Scan failed.",
      );
      refresh(query || undefined);
    } catch (e) {
      setWatchNote(String(e));
    } finally {
      setWatchBusy(false);
    }
  }

  async function toggleWatched(f: WatchedFolder) {
    try {
      const r = await api.watchedFolders.enable(f.id, !f.enabled);
      if (!r.ok) setWatchNote(r.error || "Could not change that folder.");
      else refreshWatched();
    } catch (e) {
      setWatchNote(String(e));
    }
  }

  async function removeWatched(id: number) {
    try {
      const r = await api.watchedFolders.remove(id);
      if (!r.ok) setWatchNote(r.error || "Could not stop watching.");
      else {
        setWatchNote("Stopped watching — the documents indexed from it stay.");
        refreshWatched();
      }
    } catch (e) {
      setWatchNote(String(e));
    }
  }

  const refresh = useCallback(
    (q?: string) => {
      api.documents
        .list(q || undefined)
        .then((d) => {
          setDocs(d.documents);
          if (d.documents.length > 0) setHadItems(true);
          setLoadError("");
          loadedRef.current = true;
          setLoaded(true);
        })
        .catch((e) => {
          // Only the first load becomes the error empty — a later
          // search failure keeps the list and shows the error line.
          // The error card names the failure, so the top error line
          // stays silent for the first load (no double reporting).
          if (!loadedRef.current) setLoadError(String(e));
          else setError(String(e));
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
          id="new-doc-title"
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
      {!loaded && !loadError && <p className="hint">Loading…</p>}
      {loadError && (
        <EmptyState
          kind="error"
          title="Couldn’t load documents."
          body={`The list failed to load (${loadError}). No document was deleted — try again.`}
          onRetry={() => refresh(query || undefined)}
        />
      )}
      {!loadError && loaded && docs.length === 0 && query.trim() !== "" && (
        <EmptyState
          kind="no-results"
          title="Nothing matched that search."
          body="The search looked at titles and content."
          query={query.trim()}
          actionLabel="Clear search"
          onAction={() => {
            setQuery("");
            refresh();
          }}
        />
      )}
      {!loadError &&
        loaded &&
        docs.length === 0 &&
        query.trim() === "" &&
        (hadItems ? (
          <EmptyState
            kind="cleared"
            title="No documents left."
            body="You deleted the last document. Add a new one below, or drop a .txt or .md file on this panel."
            actionLabel="Add a document"
            onAction={() => {
              document.getElementById("new-doc-title")?.focus();
            }}
          />
        ) : (
          <EmptyState
            kind="first-use"
            title="No documents yet."
            body="Add your first document — Dot can summarize, draft, and compare what you add here, and cite it in chat."
            actionLabel="Add your first document"
            onAction={() => {
              document.getElementById("new-doc-title")?.focus();
            }}
          />
        ))}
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

      <h2 style={{ marginTop: 28 }}>Watched folders</h2>
      <p className="hint">
        A watched folder becomes a knowledge base: every .txt or .md
        file in it is indexed as a document Dot can search and cite.
        Scanning only reads — it never changes or deletes your files,
        and stopping watching never deletes the documents it indexed.
      </p>
      <div className="form">
        <input
          value={watchFolder}
          onChange={(e) => setWatchFolder(e.target.value)}
          placeholder="Folder to watch — e.g. C:\Users\you\Notes"
        />
        <button
          onClick={addWatched}
          disabled={watchBusy || !watchFolder.trim()}
        >
          Watch folder
        </button>
        <button
          className="ghost"
          onClick={scanAllWatched}
          disabled={watchBusy || watched.length === 0}
        >
          Scan all now
        </button>
      </div>
      {watchNote && <p className="hint">{watchNote}</p>}
      {watched.length === 0 && (
        <p className="hint">No folders watched yet.</p>
      )}
      {watched.map((f) => (
        <div key={f.id} className="card">
          <b>{f.folder}</b>
          <span className="skill-tag">
            {f.enabled ? "watching" : "paused"}
          </span>
          <div className="row">
            <button disabled={watchBusy} onClick={() => scanWatched(f.id)}>
              Scan now
            </button>
            <button className="ghost" onClick={() => toggleWatched(f)}>
              {f.enabled ? "Pause" : "Resume"}
            </button>
            <button className="danger" onClick={() => removeWatched(f.id)}>
              Stop watching
            </button>
          </div>
        </div>
      ))}

      <h2 style={{ marginTop: 28 }}>Links</h2>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Links are not read by Dot yet.
        Links added here live only in this browser session.
      </div>
      <div className="form">
        <input
          id="new-link-label"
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
      {links.length === 0 && (
        <EmptyState
          kind="first-use"
          title="No links added yet."
          body="Links live only in this browser session, and Dot does not read them yet — add one above as a bookmark."
          actionLabel="Add your first link"
          onAction={() => {
            document.getElementById("new-link-label")?.focus();
          }}
        />
      )}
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
