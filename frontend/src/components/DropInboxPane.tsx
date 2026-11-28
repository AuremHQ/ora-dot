import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type DropInboxDraft,
  type DropInboxItem,
  type DropInboxPassage,
  type DropInboxStatus,
  type DraftScore,
} from "../api/client";
import EmptyState from "./EmptyState";
import FileCard from "./FileCard";

/** Drop Inbox — one user-chosen local folder, read-only.
 *
 * New files show as an in-app badge (the tab count in App). Nothing is
 * read until the user opens an item and asks for a draft. The draft is
 * source-backed, scored, and reviewed here; the user approves the exact
 * draft and exports it — Dot never sends anything. An approved export
 * waits out a one-minute reversal window before it commits, and Stop
 * inside the window writes nothing. */

export default function DropInboxPane() {
  const [status, setStatus] = useState<DropInboxStatus | null>(null);
  const [items, setItems] = useState<DropInboxItem[]>([]);
  const [folderInput, setFolderInput] = useState("");
  const [openId, setOpenId] = useState<number | null>(null);
  const [passages, setPassages] = useState<DropInboxPassage[]>([]);
  const [instruction, setInstruction] = useState("");
  const [draft, setDraft] = useState<DropInboxDraft | null>(null);
  const [score, setScore] = useState<DraftScore | null>(null);
  const [approved, setApproved] = useState<{
    draft_id: string;
    reversal_closes_at: string;
  } | null>(null);
  const [exportName, setExportName] = useState("");
  const [pendingExport, setPendingExport] = useState<{
    export_id: string;
    destination: string;
    commit_after: string;
  } | null>(null);
  const [exportNote, setExportNote] = useState("");
  // The committed export as a file card (spec 5b): name, size,
  // [Download] [Open] — the destination path as text alone is not
  // a download. Cleared when a new export is staged.
  const [exportedFile, setExportedFile] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Empty-state kinds (spec 9b): never "No items" while loading, and
  // a failed load gets the error kind with Retry.
  const [loaded, setLoaded] = useState(false);
  const loadedRef = useRef(false);
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);

  const refresh = useCallback(() => {
    api.dropInbox
      .status()
      .then(setStatus)
      .catch((e) => setError(String(e)));
    api.dropInbox
      .list()
      .then((d) => {
        setItems(d.items);
        if (d.items.length > 0) setHadItems(true);
        setLoadError("");
        loadedRef.current = true;
        setLoaded(true);
      })
      .catch((e) => {
        if (!loadedRef.current) setLoadError(String(e));
        else setError(String(e));
      });
  }, []);

  useEffect(() => refresh(), [refresh]);

  async function configure() {
    if (!folderInput.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.configure(folderInput.trim());
      if (!r.ok) setError(r.error || "could not set the folder");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function toggleIntake() {
    if (!status || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.setIntake(!status.enabled);
      if (!r.ok) setError(r.error || "could not change intake");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function scan() {
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.scan();
      if (!r.ok) setError(r.error || "scan failed");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function openItem(id: number) {
    setBusy(true);
    setError("");
    setDraft(null);
    setScore(null);
    setApproved(null);
    setPendingExport(null);
    setExportNote("");
    try {
      const r = await api.dropInbox.read(id);
      if (!r.ok) setError(r.error || "could not read the item");
      else {
        setOpenId(id);
        setPassages(r.passages || []);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function makeDraft(id: number) {
    if (!instruction.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.draft(id, instruction.trim());
      if (!r.ok) setError(r.error || "draft failed");
      else if (r.draft && r.score) {
        setDraft(r.draft);
        setScore(r.score);
        setExportName(`reply-${id}.md`);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function approve(id: number) {
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.approve(id);
      if (!r.ok) setError(r.error || "approval failed");
      else if (r.draft_id && r.reversal_closes_at) {
        setApproved({ draft_id: r.draft_id, reversal_closes_at: r.reversal_closes_at });
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function stageExport(id: number) {
    if (!exportName.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.stageExport(id, exportName.trim());
      if (!r.ok) setError(r.error || "export failed");
      else if (r.export_id && r.destination && r.commit_after) {
        setPendingExport({
          export_id: r.export_id,
          destination: r.destination,
          commit_after: r.commit_after,
        });
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function commit() {
    if (!pendingExport || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.commitExport(pendingExport.export_id);
      if (!r.ok) {
        setError(r.error || "export commit failed");
      } else {
        setExportNote(
          `Exported to ${r.destination} — exported, not sent. Send it yourself.`,
        );
        if (r.destination) setExportedFile(r.destination);
        setPendingExport(null);
        setApproved(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function cancelExport() {
    if (!pendingExport || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.cancelExport(pendingExport.export_id);
      if (!r.ok) setError(r.error || "cancel failed");
      else {
        setPendingExport(null);
        setExportNote("Export cancelled — nothing was written.");
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  async function dismiss(id: number) {
    setBusy(true);
    setError("");
    try {
      const r = await api.dropInbox.dismiss(id);
      if (!r.ok) setError(r.error || "dismiss failed");
      else {
        if (openId === id) {
          setOpenId(null);
          setPassages([]);
          setDraft(null);
          setScore(null);
        }
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
    setBusy(false);
  }

  return (
    <div className="section-inner">
      <h2>Drop Inbox</h2>
      <p className="hint">
        One folder you pick, read-only. Dot notices new files and shows a
        badge — it reads nothing until you open an item and ask for a
        draft. Dot never sends anything: you review the exact draft and
        export it yourself.
      </p>
      {error && <p className="error">{error}</p>}

      {!status?.configured && (
        <div className="form row">
          <input
            id="drop-folder-input"
            value={folderInput}
            onChange={(e) => setFolderInput(e.target.value)}
            placeholder="Paste the folder path here"
            disabled={busy}
          />
          <button onClick={configure} disabled={!folderInput.trim() || busy}>
            Watch this folder
          </button>
        </div>
      )}
      {status?.configured && (
        <p className="hint">
          Watching (read-only): <b>{status.folder}</b> ·{" "}
          {status.supported_types.join(", ")} only ·{" "}
          {status.enabled ? "intake on" : "intake paused"} · exports go to{" "}
          {status.exports_dir}
        </p>
      )}
      <div className="form row">
        <button onClick={toggleIntake} disabled={!status?.configured || busy}>
          {status?.enabled ? "Pause intake" : "Resume intake"}
        </button>
        <button onClick={scan} disabled={!status?.configured || busy}>
          Check for new files
        </button>
      </div>

      {!loaded && !loadError && <p className="hint">Loading…</p>}
      {loadError && (
        <EmptyState
          kind="error"
          title="Couldn’t load the inbox."
          body={`The list failed to load (${loadError}). No file was read or dismissed — try again.`}
          onRetry={refresh}
        />
      )}
      {!loadError &&
        loaded &&
        items.length === 0 &&
        (status?.configured ? (
          hadItems ? (
            <EmptyState
              kind="cleared"
              title="Inbox is clear."
              body="Every item was reviewed or dismissed. Drop a new .txt or .md file in the folder and it will show up here."
            />
          ) : (
            <EmptyState
              kind="first-use"
              title="No items yet."
              body="Drop a .txt or .md file in the watched folder — Dot notices it and shows it here. Nothing is read until you open an item."
            />
          )
        ) : (
          <EmptyState
            kind="first-use"
            title="No folder watched yet."
            body="Pick a folder above and Dot will watch it (read-only) for new .txt and .md files."
            actionLabel="Pick a folder"
            onAction={() => {
              document.getElementById("drop-folder-input")?.focus();
            }}
          />
        ))}
      {items.map((item) => (
        <div key={item.id} className="card">
          <b>{item.filename}</b>{" "}
          <span className="badge">{item.state}</span>{" "}
          <span className="hint">
            noticed {new Date(item.noticed_at).toLocaleString()}
          </span>{" "}
          <button onClick={() => openItem(item.id)} disabled={busy}>
            Open to review
          </button>{" "}
          <button onClick={() => dismiss(item.id)} disabled={busy}>
            Dismiss
          </button>
        </div>
      ))}

      {openId !== null && (
        <div>
          <h3>Source — passages</h3>
          {passages.map((p) => (
            <p key={p.id}>
              <b>[{p.id}]</b> {p.text}
            </p>
          ))}
          <div className="form row">
            <input
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              placeholder="Instruction, e.g. draft a reply confirming the quote"
              disabled={busy}
            />
            <button onClick={() => makeDraft(openId)} disabled={!instruction.trim() || busy}>
              Draft a reply
            </button>
          </div>
        </div>
      )}

      {draft && score && (
        <div>
          <h3>Draft — review the exact text</h3>
          <pre>{draft.draft}</pre>
          <p>
            Score: <b>{score.score}</b> ({score.passed} passed, {score.failed}{" "}
            failed, {score.pending} pending)
            {score.blocked && (
              <span className="error"> — BLOCKED: an unsupported claim. Fix the draft.</span>
            )}
          </p>
          {score.checks.map((c) => (
            <p key={c.id}>
              <span className={`badge ${c.status}`}>{c.status}</span>{" "}
              <b>{c.description}</b> — {c.reason}
            </p>
          ))}
          {draft.missing.length > 0 && (
            <p>Missing: {draft.missing.join("; ")}</p>
          )}
          {draft.conflicts.length > 0 && (
            <p>Conflicts: {draft.conflicts.join("; ")}</p>
          )}
          {!approved && !score.blocked && (
            <button onClick={() => approve(draft.item_id)} disabled={busy}>
              Approve this exact draft
            </button>
          )}
        </div>
      )}

      {approved && (
        <div>
          <p>
            Approved. Reversal window closes{" "}
            {new Date(approved.reversal_closes_at).toLocaleTimeString()} — the
            export commits only after that. Stop inside the window and
            nothing is written.
          </p>
          <div className="form row">
            <input
              value={exportName}
              onChange={(e) => setExportName(e.target.value)}
              placeholder="reply-1.md"
              disabled={busy || pendingExport !== null}
            />
            <button
              onClick={() => stageExport(draft?.item_id ?? 0)}
              disabled={!exportName.trim() || busy || pendingExport !== null}
            >
              Stage export
            </button>
          </div>
        </div>
      )}

      {pendingExport && (
        <div>
          <p>
            Export staged to {pendingExport.destination}. Commits after{" "}
            {new Date(pendingExport.commit_after).toLocaleTimeString()}.
          </p>
          <div className="form row">
            <button onClick={commit} disabled={busy}>
              Commit export
            </button>
            <button onClick={cancelExport} disabled={busy}>
              Stop — cancel export
            </button>
          </div>
        </div>
      )}
      {exportNote && <p className="hint">{exportNote}</p>}
      {exportedFile && (
        <FileCard
          name={exportedFile.split(/[\\/]/).pop() || exportedFile}
          path={exportedFile}
        />
      )}
    </div>
  );
}
