import { useEffect, useState } from "react";
import { api, type HelloStatus, type Profile } from "../api/client";

/** Profile — LIVE. The owner's own settings, stored on this PC and
 * never sent anywhere: display name, default model, language, and
 * the per-install desktop token.
 *
 * Two honest limits, stated on the screen: the repo has no PIN, so
 * "change PIN" here rotates the desktop token (the app's actual
 * credential) — the old token stops working at once and this browser
 * signs back in when the page reloads. And the language choice is
 * saved, but the app's own buttons and labels stay in English for
 * now — translating them is a separate job.
 *
 * Lane F: Windows Hello (fingerprint / PIN) for approvals and the
 * vault, the Recall opt-in, and "Delete everything" (the one-click
 * full wipe, two confirmations). On a PC without Hello the switches
 * refuse to turn on — switching one on would block the action with
 * no way to pass the check. */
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
  // Windows Hello + wipe (lane F).
  const [hello, setHello] = useState<HelloStatus | null>(null);
  const [helloBusy, setHelloBusy] = useState(false);
  const [wipeArmed, setWipeArmed] = useState(false);
  const [wipeConfirming, setWipeConfirming] = useState(false);
  const [wiping, setWiping] = useState(false);
  const [wipeResult, setWipeResult] = useState<{
    counts: Record<string, number>;
    files_deleted: number;
  } | null>(null);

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
    api.hello.status().then(setHello).catch(() => setHello(null));
  }, []);

  async function setHelloFlag(
    key: "hello_approvals" | "hello_vault" | "recall_opt_in",
    value: boolean,
  ) {
    setHelloBusy(true);
    setError("");
    try {
      // Turning a protection ON proves Hello works first: the OS
      // prompt runs, and the token it issues goes with the switch.
      // Turning one OFF needs no check.
      let token: string | null = null;
      if (value) {
        const verified = await api.hello.verify("settings");
        if (!verified.ok || !verified.token) {
          setError(
            verified.error ||
              "Windows Hello check did not pass — nothing changed.",
          );
          return;
        }
        token = verified.token;
      }
      const r = await api.hello.settings({ [key]: value, hello_token: token });
      if (!r.ok) {
        setError(r.error || "Could not save the setting.");
        return;
      }
      setHello(r);
    } catch (e) {
      setError(String(e));
    } finally {
      setHelloBusy(false);
    }
  }

  async function wipeEverything() {
    // Two confirmations in the UI (arm → confirm) become the two
    // confirmations the API requires. When Hello is on for
    // approvals, the OS prompt runs first and its token goes with
    // the wipe.
    setWiping(true);
    setError("");
    try {
      let token: string | null = null;
      if (hello?.hello_approvals) {
        const verified = await api.hello.verify("wipe");
        if (!verified.ok || !verified.token) {
          setError(
            verified.error ||
              "Windows Hello check did not pass — nothing was deleted.",
          );
          return;
        }
        token = verified.token;
      }
      const r = await api.data.wipe(true, true, token);
      if (!r.ok) {
        setError(r.error || "Could not delete everything.");
        return;
      }
      setWipeResult({ counts: r.counts, files_deleted: r.files_deleted });
      setWipeArmed(false);
      setWipeConfirming(false);
    } catch (e) {
      setError(String(e));
    } finally {
      setWiping(false);
    }
  }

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
      <div className="card">
        <b>Windows Hello</b>
        <span className="target">
          {hello
            ? hello.available
              ? "Windows Hello is available on this PC — fingerprint or PIN."
              : hello.available_reason
            : "Checking Windows Hello…"}
        </span>
        <p className="hint" style={{ marginTop: 6 }}>
          On a shared PC a click is not enough — anyone at the keyboard
          can click Approve. With Hello on, approvals and the vault
          need the fingerprint / PIN prompt first. Dot never sees your
          fingerprint or PIN; the system prompt only answers yes or no.
        </p>
        <p className="hint" style={{ marginTop: 6 }}>
          Vault key:{" "}
          {hello?.dpapi_available
            ? hello.vault_key_wrapped
              ? "protected with Windows DPAPI — bound to this Windows user, so a copied key file is useless anywhere else."
              : "Windows DPAPI is available on this PC — the key is wrapped with it the next time Dot opens the vault."
            : "stored as a file on this PC (Windows DPAPI is not available here)."}
        </p>
        <label className="cred-check">
          <input
            type="checkbox"
            checked={hello?.hello_approvals ?? false}
            disabled={helloBusy || !hello}
            onChange={(e) =>
              setHelloFlag("hello_approvals", e.target.checked)
            }
          />
          Require Windows Hello for approvals
        </label>
        <label className="cred-check">
          <input
            type="checkbox"
            checked={hello?.hello_vault ?? false}
            disabled={helloBusy || !hello}
            onChange={(e) => setHelloFlag("hello_vault", e.target.checked)}
          />
          Lock the vault with Windows Hello
        </label>
        <label className="cred-check">
          <input
            type="checkbox"
            checked={hello?.recall_opt_in ?? false}
            disabled={helloBusy || !hello}
            onChange={(e) => setHelloFlag("recall_opt_in", e.target.checked)}
          />
          Recall snapshots (opt-in)
        </label>
        <p className="hint" style={{ marginTop: 6, marginBottom: 0 }}>
          Recall is off unless you switch it on — Dot records nothing
          on its own, and snapshots need a Hello check every time.
          Switching it off deletes every stored snapshot at once.
        </p>
        {hello && !hello.available && (
          <p className="hint" style={{ marginTop: 6, marginBottom: 0 }}>
            The switches above refuse to turn on here: this PC has no
            Hello prompt, so switching one on would block the action
            with no way to pass the check. Set up Windows Hello in
            Windows Settings first.
          </p>
        )}
      </div>

      <div className="card">
        <b>Delete everything</b>
        <span className="target">
          One click deletes ALL of Dot&apos;s data on this PC — every
          chat, memory, document, note, approval, task, audit record,
          vault login, authenticator entry, secure note, and Recall
          snapshot, plus the vault key. Your own files elsewhere on
          the PC are never touched, and the app still opens afterwards
          (empty).
        </span>
        {wipeResult ? (
          <>
            <p className="hint" style={{ marginTop: 6 }}>
              Deleted:{" "}
              {Object.entries(wipeResult.counts)
                .map(([k, v]) => `${v} ${k}`)
                .join(", ") || "nothing was stored"}
              {wipeResult.files_deleted > 0 &&
                `, ${wipeResult.files_deleted} file(s)`}
              . Everything is gone.
            </p>
            <div className="row">
              <button onClick={() => window.location.reload()}>
                Reload Dot
              </button>
            </div>
          </>
        ) : wipeConfirming ? (
          <>
            <p className="hint" style={{ marginTop: 6 }}>
              <b>Pakka delete kar dun?</b> This cannot be undone. There
              is no copy, no undo, no recovery.
            </p>
            <div className="row">
              <button
                className="danger"
                onClick={wipeEverything}
                disabled={wiping}
              >
                {wiping ? "Deleting…" : "Yes, delete everything"}
              </button>
              <button
                className="ghost"
                onClick={() => {
                  setWipeConfirming(false);
                  setWipeArmed(false);
                }}
              >
                Cancel
              </button>
            </div>
          </>
        ) : (
          <div className="row">
            <button
              className="danger"
              onClick={() => {
                if (!wipeArmed) {
                  setWipeArmed(true);
                  return;
                }
                setWipeConfirming(true);
              }}
            >
              {wipeArmed ? "Click again to confirm" : "Delete everything"}
            </button>
            {wipeArmed && (
              <button className="ghost" onClick={() => setWipeArmed(false)}>
                Cancel
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
