import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type DraftScore,
  type DropInboxDraft,
  type DropInboxItem,
} from "../api/client";
import CardShell from "./CardShell";

const INSTRUCTION = "Write a short reply to this file. Use only what the file says.";

/** Drop Inbox as a chat card. "Process" here means DRAFT: Dot reads
 * the file and writes a cited draft, with a score. Approving the draft
 * and exporting it (with its 1-minute reversal window) stay in the Drop
 * Inbox, which is still in the sidebar — this card never writes a
 * file. */
export default function InboxCard() {
  const [items, setItems] = useState<DropInboxItem[]>([]);
  const [configured, setConfigured] = useState(true);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [busyId, setBusyId] = useState<number | null>(null);
  const busy = useRef(false);
  const [note, setNote] = useState("");
  const [result, setResult] = useState<{
    id: number;
    draft: DropInboxDraft;
    score?: DraftScore;
  } | null>(null);

  const load = useCallback(() => {
    api.dropInbox
      .status()
      .then(async (s) => {
        setConfigured(s.configured);
        if (!s.configured) {
          setItems([]);
        } else {
          const l = await api.dropInbox.list("new");
          setItems(l.items);
        }
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  async function draft(id: number) {
    if (busy.current) return;
    busy.current = true;
    setBusyId(id);
    setNote("");
    setResult(null);
    try {
      const r = await api.dropInbox.draft(id, INSTRUCTION);
      if (!r.ok || !r.draft) setNote(r.error || "The draft could not be made.");
      else setResult({ id, draft: r.draft, score: r.score });
    } catch {
      setNote("The draft could not be made. Try again.");
    } finally {
      busy.current = false;
      setBusyId(null);
    }
  }

  const empty = state === "ready" && (!configured || items.length === 0);
  return (
    <CardShell
      title="Drop Inbox"
      line="Files that arrived in your Drop Inbox. Draft from one when you are ready."
      source="Drop Inbox (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load the Drop Inbox."
      emptyText={configured ? "No files waiting." : "No folder chosen yet. Pick one in the Drop Inbox."}
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      {note && <p className="note" role="status">{note}</p>}
      {items.length > 0 && (
        <ul>
          {items.map((it) => (
            <li key={it.id}>
              <strong>{it.filename}</strong>{" "}
              <button
                type="button"
                className="btn"
                disabled={busyId !== null}
                onClick={() => void draft(it.id)}
              >
                {busyId === it.id ? "Drafting…" : "Draft"}
              </button>
            </li>
          ))}
        </ul>
      )}
      {result && (
        <div>
          <p>{result.draft.draft}</p>
          {result.score && <p className="note">Score: {result.score.score}</p>}
          {result.draft.missing.length > 0 && (
            <p className="note">Missing: {result.draft.missing.join(", ")}</p>
          )}
          {result.draft.conflicts.length > 0 && (
            <p className="note">Conflicts: {result.draft.conflicts.join(", ")}</p>
          )}
          <p className="note">Open Drop Inbox to approve or export this draft.</p>
        </div>
      )}
    </CardShell>
  );
}
