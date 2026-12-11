// Bot roster (Phase 1 — multi-bot, MausBot borrow-list item 1).
//
// The roster lives in the sidebar, above the sections nav — not in
// a settings page nobody opens. Switching bots happens here, in
// chat; the bot's reply lands in the same chat window. A bot is a
// persona (name + job + instructions) + a skill subset + a model +
// its own thread: switching back reopens the bot's newest thread.
//
// Editor rules it follows:
// - Skills: ticked boxes are the bot's subset; NONE ticked means
//   every skill (the server stores [] for "all").
// - Model: "Default" means the global default model; anything else
//   must be a chat-capable model Ollama has installed (the server
//   refuses embedding-only models the same way the global picker
//   does). No abliterated / Dot Raw model is ever listed here.
// - Delete needs two clicks ("Delete" arms, "Pakka delete?"
//   confirms) and never deletes the bot's chats — the server moves
//   them to the main bot. The main bot cannot be deleted.

import { useState } from "react";
import type { Bot, ModelInfo, Skill } from "../api/client";

export interface BotDraft {
  name: string;
  job: string;
  instructions: string;
  model: string;
  skills: string[];
}

interface RosterProps {
  bots: Bot[];
  activeBotId: string;
  collapsed: boolean;
  models: ModelInfo[];
  defaultModel: string;
  skills: Skill[];
  onSelect: (id: string) => void;
  onCreate: (draft: BotDraft) => Promise<{ ok: boolean; error?: string }>;
  onUpdate: (
    id: string,
    patch: Partial<BotDraft>,
  ) => Promise<{ ok: boolean; error?: string }>;
  onRemove: (id: string) => Promise<{ ok: boolean; error?: string }>;
}

/** Chat-capable models only — the same rule as the server: exclude
 * only a POSITIVE embedding-only signal. Capabilities null (unknown)
 * still lists — the chat call fails loudly if it cannot chat. */
function chatModels(models: ModelInfo[]): ModelInfo[] {
  return models.filter((m) => {
    const caps = m.capabilities;
    if (!caps) return true;
    return !(caps.includes("embedding") && !caps.includes("completion"));
  });
}

export default function BotRoster({
  bots,
  activeBotId,
  collapsed,
  models,
  defaultModel,
  skills,
  onSelect,
  onCreate,
  onUpdate,
  onRemove,
}: RosterProps) {
  // Editing: null = no editor, "new" = creating, or a bot id.
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [draft, setDraft] = useState<BotDraft>({
    name: "",
    job: "",
    instructions: "",
    model: "",
    skills: [],
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [deleteArm, setDeleteArm] = useState<string | null>(null);

  const chatCapable = chatModels(models);

  function startNew() {
    setDraft({ name: "", job: "", instructions: "", model: "", skills: [] });
    setError("");
    setDeleteArm(null);
    setEditing("new");
  }

  function startEdit(bot: Bot) {
    setDraft({
      name: bot.name,
      job: bot.job,
      instructions: bot.instructions,
      model: bot.model,
      skills: [...bot.skills],
    });
    setError("");
    setDeleteArm(null);
    setEditing(bot.id);
  }

  function toggleSkill(name: string) {
    setDraft((d) => ({
      ...d,
      skills: d.skills.includes(name)
        ? d.skills.filter((s) => s !== name)
        : [...d.skills, name],
    }));
  }

  async function save() {
    if (!draft.name.trim()) {
      setError("Give the bot a name.");
      return;
    }
    setSaving(true);
    setError("");
    const result =
      editing === "new"
        ? await onCreate(draft)
        : await onUpdate(editing as string, draft);
    setSaving(false);
    if (!result.ok) {
      setError(result.error || "Could not save the bot.");
      return;
    }
    setEditing(null);
  }

  async function remove(id: string) {
    if (deleteArm !== id) {
      setDeleteArm(id);
      return;
    }
    setDeleteArm(null);
    setSaving(true);
    const result = await onRemove(id);
    setSaving(false);
    if (!result.ok) {
      setError(result.error || "Could not delete the bot.");
      return;
    }
    setEditing(null);
  }

  if (collapsed) {
    return (
      <div className="roster rail" aria-label="Bots">
        {bots.map((b) => (
          <button
            key={b.id}
            type="button"
            className={`bot-row${b.id === activeBotId ? " active" : ""}`}
            title={b.name}
            aria-label={b.name}
            aria-current={b.id === activeBotId ? "true" : undefined}
            onClick={() => onSelect(b.id)}
          >
            <span className="nav-icon" aria-hidden="true">
              {b.name.charAt(0)}
            </span>
          </button>
        ))}
      </div>
    );
  }

  return (
    <div className="roster" aria-label="Bots">
      <div className="nav-group-label">Bots</div>
      {bots.map((b) => (
        <div
          key={b.id}
          className={`bot-row${b.id === activeBotId ? " active" : ""}`}
        >
          <button
            type="button"
            className="bot-main"
            aria-current={b.id === activeBotId ? "page" : undefined}
            aria-label={`Chat with ${b.name}`}
            onClick={() => onSelect(b.id)}
          >
            <span className="nav-icon" aria-hidden="true">
              {b.name.charAt(0)}
            </span>
            <span className="bot-text">
              <span className="bot-name">{b.name}</span>
              <span className="bot-job">{b.job || "No job set"}</span>
            </span>
            <span className="bot-model" title="Model this bot runs on">
              {b.model || `Default`}
            </span>
          </button>
          <button
            type="button"
            className="bot-edit"
            aria-label={`Edit ${b.name}`}
            title={`Edit ${b.name}`}
            onClick={() => startEdit(b)}
          >
            ✎
          </button>
        </div>
      ))}
      <button type="button" className="btn btn-sm bot-new" onClick={startNew}>
        + New bot
      </button>
      {editing !== null && (
        <div className="bot-editor">
          <label>
            Name
            <input
              type="text"
              value={draft.name}
              maxLength={40}
              placeholder="Coder"
              onChange={(e) =>
                setDraft((d) => ({ ...d, name: e.target.value }))
              }
            />
          </label>
          <label>
            Job — one line, what this bot is for
            <input
              type="text"
              value={draft.job}
              maxLength={120}
              placeholder="Code: write it, fix it, review it."
              onChange={(e) =>
                setDraft((d) => ({ ...d, job: e.target.value }))
              }
            />
          </label>
          <label>
            Instructions — how this bot should answer
            <textarea
              value={draft.instructions}
              rows={3}
              maxLength={2000}
              placeholder="You are the coding bot. …"
              onChange={(e) =>
                setDraft((d) => ({ ...d, instructions: e.target.value }))
              }
            />
          </label>
          <label>
            Model — local Ollama models only
            <select
              value={draft.model}
              onChange={(e) =>
                setDraft((d) => ({ ...d, model: e.target.value }))
              }
            >
              <option value="">Default — {defaultModel || "qwen3:8b"}</option>
              {chatCapable.map((m) => (
                <option key={m.name} value={m.name}>
                  {m.name}
                </option>
              ))}
            </select>
          </label>
          <fieldset className="bot-skills">
            <legend>Skills — leave all unticked for every skill</legend>
            {skills.map((s) => (
              <label key={s.name} className="bot-skill">
                <input
                  type="checkbox"
                  checked={draft.skills.includes(s.name)}
                  onChange={() => toggleSkill(s.name)}
                />
                {s.name}
              </label>
            ))}
          </fieldset>
          {error && (
            <p className="bot-error" role="alert">
              {error}
            </p>
          )}
          <div className="bot-editor-actions">
            <button
              type="button"
              className="btn btn-sm primary"
              disabled={saving}
              onClick={() => void save()}
            >
              {editing === "new" ? "Create bot" : "Save"}
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setEditing(null)}
            >
              Cancel
            </button>
            {editing !== "new" && editing !== "main" && (
              <button
                type="button"
                className="btn btn-sm danger"
                disabled={saving}
                onClick={() => void remove(editing as string)}
              >
                {deleteArm === editing ? "Pakka delete?" : "Delete"}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
