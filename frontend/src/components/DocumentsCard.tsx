import { useCallback, useEffect, useRef, useState } from "react";
import { api, type DocumentMatch, type DocumentRow } from "../api/client";
import CardShell from "./CardShell";

const MAX_BYTES = 10 * 1024 * 1024;

/** Documents as a chat card: the list, a search box and "Add a file"
 * (text or PDF, up to 10 MB — the server checks again). The search
 * word is saved on the card, so a reload shows the same search. */
export default function DocumentsCard({
  initialQuery = "",
  onStateChange,
}: {
  initialQuery?: string;
  onStateChange?: (patch: { q: string }) => void;
}) {
  const [docs, setDocs] = useState<(DocumentRow | DocumentMatch)[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [q, setQ] = useState(initialQuery);
  const [note, setNote] = useState("");
  const [uploading, setUploading] = useState(false);
  const busy = useRef(false);

  const load = useCallback((query: string) => {
    api.documents
      .list(query || undefined)
      .then((d) => {
        setDocs(d.documents);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  // The first load uses the saved search word.
  useEffect(() => load(initialQuery), [load, initialQuery]);

  function search() {
    const query = q.trim();
    onStateChange?.({ q: query });
    load(query);
  }

  async function onFile(file: File | undefined) {
    if (!file || busy.current) return;
    if (file.size > MAX_BYTES) {
      setNote("That file is over 10 MB. Pick a smaller one.");
      return;
    }
    busy.current = true;
    setUploading(true);
    setNote("");
    try {
      const r = await api.documents.upload(file);
      if (!r.ok) setNote(r.error || "That file was not added.");
      else load(q.trim());
    } catch {
      setNote("That file was not added. Try again.");
    } finally {
      busy.current = false;
      setUploading(false);
    }
  }

  const empty = state === "ready" && docs.length === 0;
  return (
    <CardShell
      title="Documents"
      line="Your documents. Search them, or add a file (text or PDF, up to 10 MB)."
      source="Documents (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load documents."
      emptyText={q.trim() ? `No documents match “${q.trim()}”.` : "No documents yet."}
      onRetry={() => {
        setState("loading");
        load(q.trim());
      }}
    >
      <div className="actions" style={{ marginTop: 4 }}>
        <label>
          <span className="note">Search documents</span>{" "}
          <input
            aria-label="Search documents"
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
        <label className="btn">
          {uploading ? "Adding…" : "Add a file"}
          <input
            type="file"
            aria-label="Add a file"
            accept=".txt,.md,.csv,.json,.log,.pdf"
            style={{ display: "none" }}
            disabled={uploading}
            onChange={(e) => {
              void onFile(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
        </label>
      </div>
      {note && <p className="note" role="status">{note}</p>}
      {docs.length > 0 && (
        <ul>
          {docs.map((d) => (
            <li key={d.id}>
              <strong>{d.title}</strong>
              {"snippet" in d && d.snippet ? <div className="note">{d.snippet}</div> : null}
            </li>
          ))}
        </ul>
      )}
    </CardShell>
  );
}
