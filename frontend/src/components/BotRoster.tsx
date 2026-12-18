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
// - Delete needs two clicks ("Delete" arms, "Really delete?"
//   confirms) and never deletes the bot's chats — the server moves
//   them to the main bot. The main bot cannot be deleted.

import { useEffect, useRef, useState } from "react";
import type {
  Bot,
  BotCustomSkill,
  ModelInfo,
  PlaybookApplied,
  PlaybookPreview,
  Skill,
} from "../api/client";

export interface BotDraft {
  name: string;
  job: string;
  instructions: string;
  model: string;
  skills: string[];
  // Phase 6: the bot's own local Piper voice id; "" = default.
  voice: string;
  // Skill/plugin files added to this one bot only.
  custom_skills: BotCustomSkill[];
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
  // Phase 6: downloaded local Piper voices for the voice picker,
  // and the team-playbook export/import (one Markdown file).
  voices?: string[];
  onPlaybookExport?: () => Promise<{
    ok: boolean;
    filename?: string;
    markdown?: string;
    error?: string;
  }>;
  onPlaybookPreview?: (markdown: string) => Promise<PlaybookPreview>;
  onPlaybookApply?: (
    markdown: string,
    planHash: string,
  ) => Promise<PlaybookApplied>;
  /** The chat input's bot selector asks to open the editor here
   * (Edit a bot, or New). `n` changes on every request. */
  editRequest?: { id: string | "new"; n: number } | null;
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
  voices = [],
  onPlaybookExport,
  onPlaybookPreview,
  onPlaybookApply,
  editRequest = null,
}: RosterProps) {
  // Editing: null = no editor, "new" = creating, or a bot id.
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [draft, setDraft] = useState<BotDraft>({
    name: "",
    job: "",
    instructions: "",
    model: "",
    skills: [],
    voice: "",
    custom_skills: [],
  });
  const [saving, setSaving] = useState(false);
  const [skillNote, setSkillNote] = useState("");
  const skillFile = useRef<HTMLInputElement>(null);
  const [error, setError] = useState("");
  const [deleteArm, setDeleteArm] = useState<string | null>(null);
  // Phase 6 playbook import: file text + previewed plan wait here
  // until the user clicks Apply — nothing applies on file pick.
  const [playbookText, setPlaybookText] = useState("");
  const [playbookPreview, setPlaybookPreview] =
    useState<PlaybookPreview | null>(null);
  const [playbookNote, setPlaybookNote] = useState("");
  const playbookFile = useRef<HTMLInputElement>(null);

  const chatCapable = chatModels(models);

  // Open the editor when the chat input's selector asks for it.
  const lastRequest = useRef(0);
  useEffect(() => {
    if (!editRequest || editRequest.n === lastRequest.current) return;
    lastRequest.current = editRequest.n;
    if (editRequest.id === "new") {
      startNew();
    } else {
      const b = bots.find((x) => x.id === editRequest.id);
      if (b) startEdit(b);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editRequest]);

  function startNew() {
    setDraft({
      name: "",
      job: "",
      instructions: "",
      model: "",
      skills: [],
      voice: "",
      custom_skills: [],
    });
    setSkillNote("");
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
      voice: bot.voice || "",
      custom_skills: [...(bot.custom_skills || [])],
    });
    setSkillNote("");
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

  async function addSkillFile(file: File) {
    // One skill/plugin file for THIS bot only (.md/.txt/.json).
    // It rides as instructions in this bot's prompt — code in the
    // file is never run. Saving scans it with SkillSpector first;
    // a blocked scan refuses the save with the reason.
    setSkillNote("");
    if (!/\.(md|txt|json)$/i.test(file.name)) {
      setSkillNote(
        "Only a .md, .txt or .json skill file works — code files are not run.",
      );
      return;
    }
    if (draft.custom_skills.length >= 5) {
      setSkillNote("At most 5 custom skills on one bot.");
      return;
    }
    const content = await file.text();
    if (!content.trim()) {
      setSkillNote("The file is empty.");
      return;
    }
    if (content.length > 20000) {
      setSkillNote("The file is too big — up to 20,000 characters works.");
      return;
    }
    const name = file.name
      .replace(/\.(md|txt|json)$/i, "")
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 64);
    if (!name) {
      setSkillNote("The file name must be slug-like, e.g. proofchain.md");
      return;
    }
    if (draft.custom_skills.some((c) => c.name === name)) {
      setSkillNote(`'${name}' is already on this bot — remove it first.`);
      return;
    }
    setDraft((d) => ({
      ...d,
      custom_skills: [
        ...d.custom_skills,
        { name, filename: file.name, content },
      ],
    }));
    setSkillNote(
      `'${name}' added — on Save a SkillSpector scan runs, then it applies to this bot only.`,
    );
  }

  function removeSkillFile(name: string) {
    setDraft((d) => ({
      ...d,
      custom_skills: d.custom_skills.filter((c) => c.name !== name),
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

  async function exportPlaybook() {
    if (!onPlaybookExport) return;
    setPlaybookNote("");
    const result = await onPlaybookExport();
    if (!result.ok || !result.markdown) {
      setPlaybookNote(result.error || "Could not export the playbook.");
      return;
    }
    const url = URL.createObjectURL(
      new Blob([result.markdown], { type: "text/markdown" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = result.filename || "dot-playbook.md";
    a.click();
    URL.revokeObjectURL(url);
    setPlaybookNote(
      "Playbook downloaded — one Markdown file, no secrets in it.",
    );
  }

  async function pickPlaybook(file: File) {
    if (!onPlaybookPreview) return;
    setPlaybookNote("");
    setPlaybookPreview(null);
    const text = await file.text();
    setPlaybookText(text);
    const preview = await onPlaybookPreview(text);
    if (!preview.ok) {
      setPlaybookNote(preview.error || "That file is not a playbook.");
      return;
    }
    setPlaybookPreview(preview);
  }

  async function applyPlaybook() {
    if (!onPlaybookApply || !playbookPreview?.plan_hash) return;
    const result = await onPlaybookApply(
      playbookText,
      playbookPreview.plan_hash,
    );
    if (!result.ok) {
      setPlaybookNote(result.error || "Import refused.");
      return;
    }
    const created = [
      ...(result.created?.bots ?? []).map((n) => `bot ${n}`),
      ...(result.created?.automations ?? []).map(
        (n) => `automation ${n} (disabled)`,
      ),
    ];
    const secrets = (result.webhook_secrets ?? [])
      .map((w) => `${w.name} webhook secret (shown once): ${w.secret}`)
      .join(" ");
    setPlaybookNote(
      `Imported: ${created.length ? created.join(", ") : "nothing new"}.` +
        (result.conflicts?.length
          ? ` Conflicts skipped, never overwritten: ${result.conflicts.join(", ")}.`
          : "") +
        (secrets ? ` ${secrets}` : ""),
    );
    setPlaybookPreview(null);
    setPlaybookText("");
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
            {b.voice && (
              <span
                className="bot-voice"
                title="This bot's own local Piper voice"
              >
                {b.voice}
              </span>
            )}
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
      {onPlaybookExport && onPlaybookPreview && onPlaybookApply && (
        <div className="playbook">
          <div className="playbook-actions">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void exportPlaybook()}
            >
              Export playbook
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => playbookFile.current?.click()}
            >
              Import playbook
            </button>
            <input
              ref={playbookFile}
              type="file"
              accept=".md,text/markdown"
              hidden
              aria-label="Playbook file"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void pickPlaybook(file);
              }}
            />
          </div>
          {playbookPreview?.plan && (
            <div className="playbook-preview">
              <p>
                <strong>Import preview</strong> — nothing applies
                until you click Apply. Conflicts are skipped, never
                overwritten. Automations land disabled.
              </p>
              {(["bots", "skills", "automations"] as const).map(
                (group) => (
                  <ul key={group}>
                    {playbookPreview.plan![group].map((entry) => (
                      <li key={`${group}-${entry.name}`}>
                        {group.slice(0, -1)} {entry.name}:{" "}
                        {entry.action}
                        {entry.detail ? ` — ${entry.detail}` : ""}
                      </li>
                    ))}
                  </ul>
                ),
              )}
              {playbookPreview.plan.warnings.map((w) => (
                <p key={w} className="playbook-warning">
                  {w}
                </p>
              ))}
              <div className="bot-editor-actions">
                <button
                  type="button"
                  className="btn btn-sm primary"
                  onClick={() => void applyPlaybook()}
                >
                  Apply import
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setPlaybookPreview(null);
                    setPlaybookText("");
                  }}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
          {playbookNote && (
            <p className="playbook-note" role="status">
              {playbookNote}
            </p>
          )}
        </div>
      )}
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
              rows={6}
              maxLength={4000}
              placeholder="You are the coding bot. …"
              onChange={(e) =>
                setDraft((d) => ({ ...d, instructions: e.target.value }))
              }
            />
          </label>
          <details className="bot-advanced">
            <summary>Advanced — model for this bot</summary>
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
          </details>
          <label>
            Voice — this bot&apos;s own local Piper voice
            <select
              value={draft.voice}
              onChange={(e) =>
                setDraft((d) => ({ ...d, voice: e.target.value }))
              }
            >
              <option value="">Default voice (reply language)</option>
              {draft.voice && !voices.includes(draft.voice) && (
                <option value={draft.voice}>
                  {draft.voice} (not downloaded yet)
                </option>
              )}
              {voices.map((v) => (
                <option key={v} value={v}>
                  {v}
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
          <fieldset className="bot-skills">
            <legend>
              Your skill / plugin file — for this bot only
            </legend>
            <p className="playbook-note">
              Add a .md / .txt / .json file. It applies to every
              answer from this bot only; other bots do not get it.
              Code is not run — the file applies as instructions.
              On Save a SkillSpector scan runs.
            </p>
            {draft.custom_skills.map((c) => (
              <div key={c.name} className="bot-skill">
                <span>
                  {c.name} ({c.filename})
                </span>{" "}
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`Remove skill ${c.name}`}
                  onClick={() => removeSkillFile(c.name)}
                >
                  Remove
                </button>
              </div>
            ))}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => skillFile.current?.click()}
            >
              + Add skill / plugin file
            </button>
            <input
              ref={skillFile}
              type="file"
              accept=".md,.txt,.json,text/markdown,text/plain,application/json"
              hidden
              aria-label="Skill or plugin file for this bot"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void addSkillFile(file);
              }}
            />
            {skillNote && (
              <p className="playbook-note" role="status">
                {skillNote}
              </p>
            )}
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
                {deleteArm === editing ? "Really delete?" : "Delete"}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
