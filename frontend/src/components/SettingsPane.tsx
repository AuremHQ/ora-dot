import { useEffect, useState } from "react";
import {
  api,
  type AppSettings,
  type AutonomyDigest as AutonomyDigestData,
  type AutonomySettings,
  type Diagnostics,
  type Health,
  type Profile,
  type VoiceSettings,
} from "../api/client";
import type { SectionId } from "../sections";
import AutonomyDigest from "./AutonomyDigest";

/** Settings (presentation guide spec 12) — the gear at the bottom
 * of the left sidebar opens this, not the Profile pane.
 *
 * Six pages: General / Model / Notifications / Shortcuts / Privacy /
 * About. Every row shows its current value at a glance. The big
 * three sit on top of General: approval mode, notifications, voice.
 * Everything autosaves — a toggle or a select saves at once, a text
 * field saves when you leave it, and the page says "Saved ✓".
 * Dangerous settings live at the bottom of Privacy, with the delete
 * rules from feature 11 (two-confirm + 60 s Undo; delete-all = type
 * the name).
 *
 * Honest limits, stated on the pages: the approval mode is shown,
 * not switched here — switching arrives with the autonomy pill
 * (spec 24). Dot sends no desktop notifications yet, so the
 * Notifications switches are saved preferences the toast / OS-notify
 * build will honour. */
type SettingsPage =
  | "general"
  | "model"
  | "notifications"
  | "shortcuts"
  | "privacy"
  | "about";

const PAGES: { id: SettingsPage; label: string }[] = [
  { id: "general", label: "General" },
  { id: "model", label: "Model" },
  { id: "notifications", label: "Notifications" },
  { id: "shortcuts", label: "Shortcuts" },
  { id: "privacy", label: "Privacy" },
  { id: "about", label: "About" },
];

const SHORTCUTS: { keys: string; does: string }[] = [
  { keys: "Ctrl+B", does: "Collapse / expand the sidebar" },
  { keys: "Enter", does: "Send the message" },
  { keys: "Shift+Enter", does: "New line in the message" },
];

export default function SettingsPane({
  theme,
  onToggleTheme,
  health,
  onOpenSection,
  onProfileSaved,
}: {
  theme: "dark" | "light";
  onToggleTheme: () => void;
  health: Health | null;
  onOpenSection: (id: SectionId) => void;
  onProfileSaved: (ownerName: string) => void;
}) {
  const [page, setPage] = useState<SettingsPage>("general");
  const [profile, setProfile] = useState<Profile | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [autonomy, setAutonomy] = useState<AutonomySettings | null>(null);
  const [digest, setDigest] = useState<AutonomyDigestData | null>(null);
  const [digestError, setDigestError] = useState("");
  const [voice, setVoice] = useState<VoiceSettings | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [modelsError, setModelsError] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [name, setName] = useState("");
  const [model, setModel] = useState("");
  const [language, setLanguage] = useState("en");
  const [rotateArmed, setRotateArmed] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [eraseName, setEraseName] = useState("");
  const [eraseArmed, setEraseArmed] = useState(false);
  const [erasing, setErasing] = useState(false);
  const [diag, setDiag] = useState<Diagnostics | null>(null);
  const [diagBusy, setDiagBusy] = useState(false);
  const [diagError, setDiagError] = useState("");

  async function runDiagnostics() {
    setDiagBusy(true);
    setDiagError("");
    try {
      setDiag(await api.diagnostics());
    } catch (e) {
      setDiagError(String(e));
    } finally {
      setDiagBusy(false);
    }
  }

  useEffect(() => {
    api.profile
      .get()
      .then((p) => {
        setProfile(p);
        setName(p.owner?.name ?? "");
        setModel(p.owner?.default_model ?? "");
        setLanguage(p.language);
      })
      .catch((e) => setError(String(e)));
    api.settings
      .get()
      .then((r) => setSettings(r.settings))
      .catch((e) => setError(String(e)));
    api.autonomy.pack
      .get()
      .then((r) => setAutonomy(r.settings))
      .catch(() => undefined);
    api.autonomy.pack
      .digest()
      .then((r) => setDigest(r.digest))
      .catch((e) => setDigestError(String(e)));
    api.voice
      .settings()
      .then((r) => setVoice(r.settings))
      .catch(() => undefined);
    api.models()
      .then((r) => {
        setModels((r.models ?? []).map((m) => m.name));
        if (r.error) setModelsError(String(r.error));
      })
      .catch((e) => setModelsError(String(e)))
      .finally(() => setLoading(false));
  }, []);

  function flashSaved() {
    setSaved(true);
    window.setTimeout(() => setSaved(false), 2000);
  }

  async function saveProfile(patch: {
    name?: string;
    default_model?: string;
    language?: string;
  }) {
    setError("");
    try {
      const r = await api.profile.update(patch);
      if (!r.ok || !r.profile) {
        setError(r.error || "Could not save.");
        return;
      }
      setProfile(r.profile);
      onProfileSaved(r.profile.owner?.name ?? "");
      flashSaved();
    } catch (e) {
      setError(String(e));
    }
  }

  async function saveSettings(patch: Partial<AppSettings>) {
    setError("");
    try {
      const r = await api.settings.update(patch);
      if (!r.ok || !r.settings) {
        setError(r.error || "Could not save.");
        return;
      }
      setSettings(r.settings);
      flashSaved();
    } catch (e) {
      setError(String(e));
    }
  }

  async function saveAutonomy(patch: {
    mode?: AutonomySettings["mode"];
    kill_switch?: boolean;
  }) {
    setError("");
    try {
      const r = await api.autonomy.pack.update(patch);
      if (!r.ok || !r.settings) {
        setError(r.error || "Could not save.");
        return;
      }
      setAutonomy(r.settings);
      flashSaved();
    } catch (e) {
      setError(String(e));
    }
  }

  async function rotateToken() {
    if (!rotateArmed) {
      // Two clicks on purpose: rotating signs this browser out until
      // the page reloads, so it must never happen by accident.
      setRotateArmed(true);
      return;
    }
    setRotating(true);
    setError("");
    try {
      const r = await api.profile.rotateToken();
      if (!r.ok) {
        setError(r.error || "Could not rotate the token.");
        setRotateArmed(false);
        return;
      }
      window.location.reload();
    } catch (e) {
      setError(String(e));
      setRotateArmed(false);
    } finally {
      setRotating(false);
    }
  }

  async function eraseAll() {
    const ownerName = profile?.owner?.name ?? "";
    if (!ownerName || eraseName !== ownerName) return;
    if (!eraseArmed) {
      // The typed name is the confirmation (feature 11); the second
      // click is the pause that stops a slip of the finger.
      setEraseArmed(true);
      return;
    }
    setErasing(true);
    setError("");
    try {
      const r = await api.settings.eraseAll(eraseName);
      if (!r.ok) {
        setError(r.error || "Could not erase.");
        setEraseArmed(false);
        return;
      }
      window.location.reload();
    } catch (e) {
      setError(String(e));
      setEraseArmed(false);
    } finally {
      setErasing(false);
    }
  }

  const ownerName = profile?.owner?.name ?? "";
  const voiceSummary = voice
    ? `Reply ${voice.reply_language || "—"} · voice ${voice.voice || "not set"} · listen ${voice.asr_language || "—"}`
    : "Voice settings not loaded yet.";

  if (loading) {
    return (
      <div className="section-inner">
        <h2>Settings</h2>
        <p className="hint">Loading your settings…</p>
      </div>
    );
  }

  return (
    <div className="section-inner settings">
      <h2>Settings</h2>
      <p className="hint">
        Everything here lives on this PC only. Changes save themselves
        — there is no Save button.
      </p>
      {error && <p className="error">{error}</p>}
      {saved && (
        <p className="hint">
          <span className="badge ok">Saved ✓</span>
        </p>
      )}
      <div className="settings-nav" role="tablist" aria-label="Settings pages">
        {PAGES.map((p) => (
          <button
            key={p.id}
            type="button"
            role="tab"
            aria-selected={page === p.id}
            className={page === p.id ? "active" : ""}
            onClick={() => setPage(p.id)}
          >
            {p.label}
          </button>
        ))}
      </div>

      {page === "general" && (
        <div>
          <h3>The big three</h3>
          <div className="card">
            <b>Approval mode — Ask before acting</b>
            <span className="target">
              Dot asks before every change. Deletes need two
              confirmations. Nothing runs on its own.
            </span>
            <div className="row">
              <button type="button" onClick={() => setPage("privacy")}>
                See the delete rules
              </button>
            </div>
            <span className="hint">
              Switching modes arrives with the autonomy pill — this page
              shows the mode, it does not switch it.
            </span>
          </div>
          <div className="card">
            <b>Autonomy — {autonomy?.mode ?? "…"}</b>
            <span className="target">
              Dot does routine work on its own; hard gates (money,
              delete, public, blacklist files) always need your
              tap.{" "}
              {autonomy
                ? autonomy.kill_switch
                  ? "Kill switch is ON — all automation is off."
                  : autonomy.lanes_enabled
                    ? "Lanes are ON."
                    : "Lanes are off."
                : ""}
            </span>
            <div className="row">
              <label>
                Mode{" "}
                <select
                  aria-label="Autonomy mode"
                  value={autonomy?.mode ?? "SEMI"}
                  onChange={(e) =>
                    saveAutonomy({
                      mode: e.target.value as AutonomySettings["mode"],
                    })
                  }
                >
                  <option value="AUTO">AUTO</option>
                  <option value="SEMI">SEMI</option>
                  <option value="SUPERVISED">SUPERVISED</option>
                </select>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={autonomy?.kill_switch ?? false}
                  onChange={(e) =>
                    saveAutonomy({ kill_switch: e.target.checked })
                  }
                />{" "}
                Stop all automation (kill switch)
              </label>
            </div>
            <AutonomyDigest digest={digest} error={digestError} />
          </div>
          <div className="card">
            <b>
              Notifications —{" "}
              {settings
                ? settings.notifications_enabled
                  ? "On"
                  : "Off"
                : "…"}
            </b>
            <span className="target">
              {settings?.notify_long_tasks
                ? "Long tasks notify when they finish."
                : "Long tasks do not notify."}{" "}
              {settings?.quiet_hours
                ? "Quiet hours 22:00–08:00."
                : "No quiet hours."}
            </span>
            <div className="row">
              <button type="button" onClick={() => setPage("notifications")}>
                Change in Notifications
              </button>
            </div>
          </div>
          <div className="card">
            <b>Voice — {voiceSummary}</b>
            <div className="row">
              <button type="button" onClick={() => onOpenSection("voice")}>
                Open the Voice section
              </button>
            </div>
          </div>

          <h3>General</h3>
          <div className="form">
            <label>
              Display name
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                onBlur={() => {
                  if (name.trim() && name.trim() !== ownerName) {
                    saveProfile({ name: name.trim() });
                  }
                }}
                placeholder="Your name — e.g. Teji"
              />
            </label>
            <label>
              Language
              <select
                value={language}
                onChange={(e) => {
                  setLanguage(e.target.value);
                  saveProfile({ language: e.target.value });
                }}
              >
                {(profile?.languages ?? [{ value: "en", label: "English" }]).map(
                  (l) => (
                    <option key={l.value} value={l.value}>
                      {l.label}
                    </option>
                  ),
                )}
              </select>
            </label>
            <p className="hint" style={{ marginBottom: 0 }}>
              Saved here. The app&apos;s own buttons and labels stay in
              English for now — translating them is a separate job.
            </p>
            <label>
              Theme — {theme === "dark" ? "Dark" : "Light"}
              <span className="row">
                <button type="button" onClick={onToggleTheme}>
                  Switch to {theme === "dark" ? "light" : "dark"} theme
                </button>
              </span>
            </label>
          </div>
        </div>
      )}

      {page === "model" && (
        <div>
          <h3>Main model</h3>
          <p className="hint">
            Main model for the whole Dot: <b>{health?.model ?? model ?? "…"}</b>
            {health && !health.ollama_available
              ? " — Ollama is down, so the list below is empty. Type the model name instead."
              : ""}
          </p>
          <div className="form">
            {models.length > 0 ? (
              <label>
                Main model
                <select
                  value={model}
                  onChange={(e) => {
                    setModel(e.target.value);
                    saveProfile({ default_model: e.target.value });
                  }}
                >
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                  {!models.includes(model) && model && (
                    <option value={model}>{model} (not pulled)</option>
                  )}
                </select>
              </label>
            ) : (
              <label>
                Main model
                <input
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  onBlur={() => {
                    if (model.trim()) {
                      saveProfile({ default_model: model.trim() });
                    }
                  }}
                  placeholder="e.g. qwen3:8b"
                />
              </label>
            )}
            <p className="hint" style={{ marginBottom: 0 }}>
              {modelsError
                ? `Could not list models: ${modelsError}. `
                : ""}
              The model must be pulled in Ollama first — Dot applies the
              new model at once, no restart needed.
            </p>
          </div>
        </div>
      )}

      {page === "notifications" && (
        <div>
          <h3>Notifications</h3>
          <p className="hint">
            Dot sends no desktop notifications yet — these switches are
            saved now, and the toast / desktop-notification build will
            honour them. Change this in Settings → Notifications is
            where in-chat links point.
          </p>
          <div className="form">
            <label className="switch-row">
              <span>
                Notifications —{" "}
                {settings?.notifications_enabled ? "On" : "Off"}
              </span>
              <input
                type="checkbox"
                checked={settings?.notifications_enabled ?? true}
                onChange={(e) =>
                  saveSettings({ notifications_enabled: e.target.checked })
                }
              />
            </label>
            <label className="switch-row">
              <span>
                Notify when a long task finishes —{" "}
                {settings?.notify_long_tasks ? "On" : "Off"}
              </span>
              <input
                type="checkbox"
                checked={settings?.notify_long_tasks ?? true}
                onChange={(e) =>
                  saveSettings({ notify_long_tasks: e.target.checked })
                }
              />
            </label>
            <label className="switch-row">
              <span>
                Quiet hours 22:00–08:00 —{" "}
                {settings?.quiet_hours ? "On" : "Off"}
              </span>
              <input
                type="checkbox"
                checked={settings?.quiet_hours ?? true}
                onChange={(e) =>
                  saveSettings({ quiet_hours: e.target.checked })
                }
              />
            </label>
            <p className="hint" style={{ marginBottom: 0 }}>
              Quiet hours mean no notifications overnight, except a
              blocker. Approvals waiting are never silent — they stay in
              the Approvals section either way.
            </p>
          </div>
        </div>
      )}

      {page === "shortcuts" && (
        <div>
          <h3>Shortcuts</h3>
          <p className="hint">
            Every shortcut also works by clicking — nothing here is
            keyboard-only.
          </p>
          {SHORTCUTS.map((s) => (
            <div key={s.keys} className="card">
              <b>{s.keys}</b>
              <span className="target">{s.does}</span>
            </div>
          ))}
        </div>
      )}

      {page === "privacy" && (
        <div>
          <h3>Privacy</h3>
          <p className="hint">
            Everything runs on this PC — nothing leaves it. Dot never
            sends your chats, documents, or logins anywhere.
          </p>
          <div className="card">
            <b>Desktop token</b>
            <span className="target">
              {profile?.security.desktop_token_set
                ? "Set (per-install, never shown)"
                : "Not set yet — it is created the first time this app loads"}
            </span>
            <p className="hint" style={{ marginTop: 6 }}>
              Dot has no PIN — the desktop token is the credential that
              proves this computer is the desktop. Rotating it is the
              &ldquo;change PIN&rdquo;: the old token stops working at once,
              paired phones keep working, and this browser signs back in
              when the page reloads.
            </p>
            <div className="row">
              <button
                className="danger"
                onClick={rotateToken}
                disabled={rotating}
              >
                {rotating
                  ? "Rotating…"
                  : rotateArmed
                    ? "Click again to rotate the token"
                    : "Rotate desktop token"}
              </button>
              {rotateArmed && !rotating && (
                <button className="ghost" onClick={() => setRotateArmed(false)}>
                  Cancel
                </button>
              )}
            </div>
          </div>
          <div className="card">
            <b>Delete rules</b>
            <span className="target">
              A delete needs two confirmations, naming the exact thing.
              An approved change can be undone for 60 seconds. Archive
              comes before delete wherever it exists.
            </span>
          </div>

          <h3 style={{ color: "var(--danger, #ef4444)" }}>
            Dangerous — erase everything
          </h3>
          <div className="card danger-zone">
            <b>Delete all Dot data</b>
            <span className="target">
              Erases every chat, document, note, memory, approval,
              scheduled task, saved login, Drop Inbox item, citation, and
              browser-agent run. Your owner name, your settings, paired
              devices, and the audit log stay — the erase itself is
              written in the log.
            </span>
            <p className="hint" style={{ marginTop: 6 }}>
              Type the owner&apos;s name to confirm:{" "}
              <b>{ownerName || "(no owner set up yet)"}</b>
            </p>
            <div className="form">
              <input
                value={eraseName}
                onChange={(e) => {
                  setEraseName(e.target.value);
                  setEraseArmed(false);
                }}
                placeholder={`Type ${ownerName || "the owner name"} to erase everything`}
                disabled={!ownerName || erasing}
                aria-label="Type the owner name to erase everything"
              />
              <div className="row">
                <button
                  className="danger"
                  onClick={eraseAll}
                  disabled={
                    !ownerName ||
                    eraseName !== ownerName ||
                    erasing
                  }
                >
                  {erasing
                    ? "Erasing…"
                    : eraseArmed
                      ? "Click again — erase everything"
                      : "Erase everything"}
                </button>
                {eraseArmed && !erasing && (
                  <button className="ghost" onClick={() => setEraseArmed(false)}>
                    Cancel
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {page === "about" && (
        <div>
          <h3>About</h3>
          <div className="card">
            <b>ORA Dot</b>
            <span className="target">
              Local-first assistant — model {health?.model ?? "…"} ·{" "}
              {health
                ? health.ollama_available
                  ? "Ollama answering"
                  : "Ollama down"
                : "Ollama status unknown"}
            </span>
            {health && (
              <span className="target">Ollama: {health.ollama_url}</span>
            )}
            <span className="target">
              Local address: {profile?.local_address ?? "…"}
            </span>
            <span className="target">
              Data on this PC: {profile?.data_dir ?? "…"}
            </span>
            <span className="target">
              Everything runs on this PC — nothing leaves it.
            </span>
          </div>
          <h3>Why is Dot stuck? Self-check</h3>
          <div className="card">
            <b>Dot checks itself</b>
            <span className="target">
              Port, Ollama, brain model, data folder, database,
              disk — in plain words, with the fix for each problem.
            </span>
            <div className="row">
              <button onClick={runDiagnostics} disabled={diagBusy}>
                {diagBusy ? "Checking…" : "Run self-check"}
              </button>
            </div>
            {diagError && <p className="hint">{diagError}</p>}
            {diag && (
              <>
                <span className="target">{diag.summary}</span>
                {diag.checks.map((c) => (
                  <span className="target" key={c.id}>
                    {c.status === "ok"
                      ? "✅"
                      : c.status === "warn"
                        ? "⚠️"
                        : "❌"}{" "}
                    <b>{c.label}:</b> {c.message}
                    {c.fix ? <> Fix: {c.fix}</> : null}
                  </span>
                ))}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
