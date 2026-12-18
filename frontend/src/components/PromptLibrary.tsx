import { useEffect, useState } from "react";
import { api, type SavedPrompt } from "../api/client";

/** Prompt library (Dot v2 chat table-stakes): the user's saved
 * prompts, in the composer. Picking one puts its text in the input
 * box — it never sends anything by itself. Saving takes the text
 * already in the box. Deleting asks twice (house rule). */

export default function PromptLibrary({
  input,
  onInsert,
}: {
  input: string;
  onInsert: (text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [prompts, setPrompts] = useState<SavedPrompt[]>([]);
  const [title, setTitle] = useState("");
  const [error, setError] = useState("");
  const [deleteArmed, setDeleteArmed] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    api.prompts
      .list()
      .then((r) => setPrompts(r.prompts))
      .catch((e) => setError(String(e)));
  }, [open ]);

  async function saveCurrent() {
    const body = input.trim();
    const name = title.trim();
    if (!body || !name || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.prompts.create(name, body);
      if (!r.ok || !r.prompt) {
        setError(r.error || "Could not save the prompt.");
        return;
      }
      setPrompts((p) => [r.prompt!, ...p]);
      setTitle("");
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function deletePrompt(id: number) {
    if (deleteArmed !== id) {
      // First click arms (house rule: delete asks twice).
      setDeleteArmed(id);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const r = await api.prompts.remove(id);
      if (!r.ok) {
        setError(r.error || "Could not delete the prompt.");
        return;
      }
      setPrompts((p) => p.filter((x) => x.id !== id));
      setDeleteArmed(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="prompt-library">
      <button
        type="button"
        className="btn btn-sm"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label="Saved prompts"
      >
        Prompts
      </button>
      {open && (
        <span className="prompt-menu" role="menu">
          {prompts.length === 0 && (
            <span className="hint">No saved prompts yet.</span>
          )}
          {prompts.map((p) => (
            <span key={p.id} className="prompt-row">
              <button
                type="button"
                className="prompt-pick"
                title={p.body}
                onClick={() => {
                  onInsert(p.body);
                  setOpen(false);
                }}
              >
                {p.title}
              </button>
              <button
                type="button"
                className="prompt-del"
                onClick={() => void deletePrompt(p.id)}
                aria-label={`Delete prompt ${p.title}`}
              >
                {deleteArmed === p.id ? "Really delete?" : "✕"}
              </button>
            </span>
          ))}
          <span className="prompt-save">
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Name for this prompt"
              aria-label="Name for this prompt"
            />
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void saveCurrent()}
              disabled={busy || !input.trim() || !title.trim()}
              title="Save what is in the box as a prompt"
            >
              Save this
            </button>
          </span>
          {error && <span className="error">{error}</span>}
        </span>
      )}
    </span>
  );
}
