import { useEffect, useState } from "react";
import { api, type Profile } from "../api/client";

/** Profile — LIVE. The owner's own settings, stored on this PC and
 * never sent anywhere: display name, default model, language, and
 * the per-install desktop token.
 *
 * Two honest limits, stated on the screen: the repo has no PIN, so
 * "change PIN" here rotates the desktop token (the app's actual
 * credential) — the old token stops working at once and this browser
 * signs back in when the page reloads. And the language choice is
 * saved, but the app's own buttons and labels stay in English for
 * now — translating them is a separate job. */
export default function ProfilePane({
  onSaved,
}: {
  onSaved: (ownerName: string) => void;
}) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [model, setModel] = useState("");
  const [language, setLanguage] = useState("en");
  // Dot v2 chat table-stakes: the user's own instructions for how
  // Dot should answer, and the name Dot goes by. Both are stored
  // locally and read by the agent loop on every turn.
  const [customInstructions, setCustomInstructions] = useState("");
  const [personaName, setPersonaName] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [rotateArmed, setRotateArmed] = useState(false);
  const [rotating, setRotating] = useState(false);

  useEffect(() => {
    api.profile
      .get()
      .then((p) => {
        setProfile(p);
        setName(p.owner?.name ?? "");
        setModel(p.owner?.default_model ?? "");
        setLanguage(p.language);
        setCustomInstructions(p.custom_instructions ?? "");
        setPersonaName(p.persona_name ?? "");
        setLoading(false);
      })
      .catch((e) => {
        setError(String(e));
        setLoading(false);
      });
  }, []);

  async function save() {
    if (!name.trim() || !model.trim() || saving) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      const r = await api.profile.update({
        name: name.trim(),
        default_model: model.trim(),
        language,
        custom_instructions: customInstructions,
        persona_name: personaName,
      });
      if (!r.ok || !r.profile) {
        setError(r.error || "Could not save the profile.");
        return;
      }
      setProfile(r.profile);
      setSaved(true);
      onSaved(r.profile.owner?.name ?? "");
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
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
      // The old token is dead now, so this browser's cookie no longer
      // works. Reloading the app from loopback gets a fresh cookie.
      window.location.reload();
    } catch (e) {
      setError(String(e));
      setRotateArmed(false);
    } finally {
      setRotating(false);
    }
  }

  if (loading) {
    return (
      <div className="section-inner">
        <h2>Profile</h2>
        <p className="hint">Loading your profile…</p>
      </div>
    );
  }

  if (!profile) {
    return (
      <div className="section-inner">
        <h2>Profile</h2>
        <p className="error">{error || "Could not load the profile."}</p>
      </div>
    );
  }

  return (
    <div className="section-inner">
      <h2>Profile</h2>
      <p className="hint">
        Your settings, on this PC only. Nothing here leaves the computer.
      </p>
      {error && <p className="error">{error}</p>}
      {saved && (
        <p className="hint">
          <span className="badge ok">Saved</span> Profile updated.
        </p>
      )}

      <div className="form">
        <label>
          Display name
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Your name — e.g. Teji"
           
          />
        </label>
        <label>
          Default model
          <input
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder="e.g. qwen3:8b"
            title="The Ollama model ORA Dot uses. It must be pulled in Ollama first."
           
          />
        </label>
        <p className="hint" style={{ marginBottom: 0 }}>
          The model must be pulled in Ollama first — Dot applies the new
          model at once, no restart needed.
        </p>
        <label>
          Language
          <select
            value={language}
            onChange={(e) => setLanguage(e.target.value)}
           
          >
            {profile.languages.map((l) => (
              <option key={l.value} value={l.value}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <p className="hint" style={{ marginBottom: 0 }}>
          Saved here. The app&apos;s own buttons and labels stay in
          English for now — translating them is a separate job.
        </p>
        <label>
          What Dot calls itself (persona name)
          <input
            value={personaName}
            onChange={(e) => setPersonaName(e.target.value)}
            placeholder="e.g. Dotty — leave blank to stay ORA Dot"
            maxLength={40}
          />
        </label>
        <label>
          Custom instructions — how Dot should answer you
          <textarea
            value={customInstructions}
            onChange={(e) => setCustomInstructions(e.target.value)}
            placeholder="e.g. Keep answers short. Always give steps, not paragraphs."
            rows={3}
            maxLength={2000}
          />
        </label>
        <p className="hint" style={{ marginBottom: 0 }}>
          These go into every chat&apos;s prompt, so Dot answers your
          way. They stay on this PC and are never sent anywhere.
        </p>
        <div className="row">
          <button
            onClick={save}
            disabled={saving || !name.trim() || !model.trim()}
          >
            {saving ? "Saving…" : "Save profile"}
          </button>
        </div>
      </div>

      <div className="card">
        <b>About this PC</b>
        <span className="target">Local address: {profile.local_address}</span>
        <span className="target">Data on this PC: {profile.data_dir}</span>
        <span className="target">
          Everything runs on this PC — nothing leaves it.
        </span>
      </div>

      <div className="card">
        <b>Security</b>
        <span className="target">
          Desktop token:{" "}
          {profile.security.desktop_token_set
            ? "set (per-install, never shown)"
            : "not set yet — it is created the first time this app loads"}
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
    </div>
  );
}
