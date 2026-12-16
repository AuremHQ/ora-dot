import { useCallback, useEffect, useRef, useState } from "react";
import { api, type MediaFile } from "../api/client";
import CardShell from "./CardShell";

function size(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/** Media as a chat card: the files Media Studio made, a search box,
 * and Use in chat, which puts the file into this conversation by its
 * plain name. The search word is saved on the card. File names are
 * shown as text, never HTML, and no folder path is shown. */
export default function MediaCard({
  conversationId,
  initialQuery = "",
  onStateChange,
  onUsed,
}: {
  conversationId: string | null;
  initialQuery?: string;
  onStateChange?: (patch: { q: string }) => void;
  onUsed?: (content: string) => void;
}) {
  const [files, setFiles] = useState<MediaFile[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [q, setQ] = useState(initialQuery);
  const [applied, setApplied] = useState(initialQuery);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const busyRef = useRef(false);

  const load = useCallback(() => {
    api.media
      .files()
      .then((d) => {
        setFiles(d.files);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  function search() {
    const w = q.trim();
    setApplied(w);
    onStateChange?.({ q: w });
  }

  async function use(name: string) {
    if (busyRef.current || !conversationId) return;
    busyRef.current = true;
    setBusy(name);
    setNote("");
    try {
      const r = await api.media.useInChat(conversationId, name);
      if (r.ok && r.content) {
        onUsed?.(r.content);
        setNote("Added to this chat.");
      } else {
        setNote("Could not use that file. Try again.");
      }
    } catch {
      setNote("Could not use that file. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }

  const shown = applied
    ? files.filter((f) => f.name.toLowerCase().includes(applied.toLowerCase()))
    : files;
  const empty = state === "ready" && files.length === 0;
  return (
    <CardShell
      title="Media"
      line="Files Media Studio made on this PC. Use one in this chat when you are ready."
      source="Media Studio (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load media."
      emptyText="No media files yet."
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      <div className="actions">
        <input
          type="search"
          value={q}
          aria-label="Search media"
          maxLength={100}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") search();
          }}
        />
        <button type="button" className="btn" onClick={search}>
          Search
        </button>
      </div>
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
      <ul>
        {shown.map((f) => (
          <li key={f.name}>
            <strong>{f.name}</strong> <span className="tag">{f.kind}</span>
            <div className="note">{size(f.size)}</div>
            <div className="actions" style={{ marginTop: 4 }}>
              <button
                type="button"
                className="btn"
                disabled={!conversationId || busy !== null}
                onClick={() => void use(f.name)}
              >
                Use in chat
              </button>
            </div>
          </li>
        ))}
      </ul>
    </CardShell>
  );
}
