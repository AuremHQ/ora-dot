import { useEffect, useState } from "react";
import {
  api,
  type BackupInfo,
  type ModelDownload,
  type Profile,
  type QuietHours,
} from "../api/client";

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
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [rotateArmed, setRotateArmed] = useState(false);
  const [rotating, setRotating] = useState(false);

  // Dot v2 lane H — backup & restore (9.8), notifications & quiet
  // hours (7.8 + 7.11), model downloads (10.10).
  const [backupInfo, setBackupInfo] = useState<BackupInfo | null>(null);
  const [backupBusy, setBackupBusy] = useState(false);
  const [backupMsg, setBackupMsg] = useState("");
  const [backupPassphrase, setBackupPassphrase] = useState("");
  const [restoreFile, setRestoreFile] = useState<File | null>(null);
  const [restorePassphrase, setRestorePassphrase] = useState("");
  const [restoreArmed, setRestoreArmed] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [quietHours, setQuietHours] = useState<QuietHours | null>(null);
  const [quietSaving, setQuietSaving] = useState(false);
  const [notifyEnabled, setNotifyEnabled] = useState(true);
  const [notifyPermission, setNotifyPermission] = useState<
    "unset" | "allowed" | "denied"
  >("unset");
  const [downloads, setDownloads] = useState<ModelDownload[]>([]);
  const [downloadsLoading, setDownloadsLoading] = useState(true);

  useEffect(() => {
    api.backup
      .info()
      .then((r) => setBackupInfo(r))
      .catch(() => {
        /* the backup card shows its error state on download */
      });
    api.notifications
      .getSettings()
      .then((r) => {
        setQuietHours(r.quiet_hours);
        setNotifyEnabled(r.notifications_enabled);
        setNotifyPermission(r.permission);
      })
      .catch(() => {
        /* quiet-hours card falls back to defaults on save */
      });
    api.downloads
      .list()
      .then((r) => setDownloads(r.downloads))
      .catch(() => {
        /* the downloads card shows empty on failure */
      })
      .finally(() => setDownloadsLoading(false));
  }, []);

  useEffect(() => {
    api.profile
      .get()
      .then((p) => {
        setProfile(p);
        setName(p.owner?.name ?? "");
        setModel(p.owner?.default_model ?? "");
        setLanguage(p.language);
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

  async function downloadBackup() {
    if (backupBusy) return;
    setBackupBusy(true);
    setError("");
    setBackupMsg("");
    try {
      const { blob, filename } = await api.backup.createBlob(
        backupPassphrase || undefined,
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      setBackupMsg(
        `Backup downloaded: ${filename} — keep it somewhere safe. ` +
          "Whoever holds the backup holds the vault: it contains the " +
          "vault key, so the saved logins in it can be opened.",
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBackupBusy(false);
    }
  }

  async function restoreBackup() {
    if (!restoreFile || restoring) return;
    if (!restoreArmed) {
      // Two clicks on purpose: a restore overwrites live data, so
      // it must never happen by accident (v2: delete = confirm twice).
      setRestoreArmed(true);
      return;
    }
    setRestoring(true);
    setError("");
    setBackupMsg("");
    try {
      const r = await api.backup.restore(
        restoreFile,
        restorePassphrase,
        true,
        true,
      );
      if (!r.ok) {
        setError(r.error || "Could not restore the backup.");
        setRestoreArmed(false);
        return;
      }
      setBackupMsg(
        "Backup restored — your chats, vault, settings and documents " +
          "are back. Reloading…",
      );
      window.location.reload();
    } catch (e) {
      setError(String(e));
      setRestoreArmed(false);
    } finally {
      setRestoring(false);
    }
  }

  async function saveNotificationSettings(
    patch: Partial<QuietHours> & {
      notifications_enabled?: boolean;
      permission?: "unset" | "allowed" | "denied";
    },
  ) {
    if (quietSaving) return;
    setQuietSaving(true);
    setError("");
    try {
      const r = await api.notifications.setSettings(patch);
      if (!r.ok) {
        setError(r.error || "Could not save notification settings.");
        return;
      }
      setQuietHours(r.quiet_hours);
      setNotifyEnabled(r.notifications_enabled);
      setNotifyPermission(r.permission);
    } catch (e) {
      setError(String(e));
    } finally {
      setQuietSaving(false);
    }
  }

  async function saveQuietHours(patch: Partial<QuietHours>) {
    if (!quietHours || quietSaving) return;
    setQuietSaving(true);
    setError("");
    try {
      const next = { ...quietHours, ...patch };
      const r = await api.notifications.setQuietHours(next);
      if (!r.ok || !r.quiet_hours) {
        setError(r.error || "Could not save quiet hours.");
        return;
      }
      setQuietHours(r.quiet_hours);
    } catch (e) {
      setError(String(e));
    } finally {
      setQuietSaving(false);
    }
  }

  async function sendTestToast() {
    setError("");
    try {
      const r = await api.notifications.test();
      if (!r.ok) setError(r.error || "Could not send a test toast.");
    } catch (e) {
      setError(String(e));
    }
  }

  async function refreshDownloads() {
    try {
      const r = await api.downloads.list();
      setDownloads(r.downloads);
    } catch {
      /* the card keeps its last list on failure */
    }
  }

  async function pauseDownload(model: string) {
    await api.downloads.pause(model).catch(() => undefined);
    await refreshDownloads();
  }

  async function cancelDownload(model: string) {
    await api.downloads.cancel(model).catch(() => undefined);
    await refreshDownloads();
  }

  async function resumeDownload(model: string) {
    await api.downloads.resume(model).catch(() => undefined);
    await refreshDownloads();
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
        <b>Backup &amp; restore</b>
        <span className="target">
          One backup holds everything: your chats, memory, vault,
          settings and documents — a zip file (or an encrypted
          .dotbackup, with a passphrase). The desktop token is never
          in a backup: it rotates, and restoring it could lock you
          out. Whoever holds the backup holds the vault — it contains
          the vault key, so keep the file somewhere safe.
        </span>
        {backupInfo && (
          <span className="target">
            This backup would hold: database{" "}
            {(backupInfo.database_bytes ?? 0).toLocaleString()} bytes,{" "}
            {backupInfo.documents_count ?? 0} documents (
            {(backupInfo.documents_bytes ?? 0).toLocaleString()} bytes),{" "}
            {backupInfo.vault_key_present ? "vault key, " : "no vault key, "}
            {backupInfo.local_env_present ? "local settings" : "no local settings"}
            .
          </span>
        )}
        {backupMsg && <p className="hint">{backupMsg}</p>}
        <label>
          Backup passphrase (optional — encrypts the backup)
          <input
            type="password"
            value={backupPassphrase}
            onChange={(e) => setBackupPassphrase(e.target.value)}
            placeholder="Leave empty for a plain zip"
            autoComplete="off"
          />
        </label>
        <div className="row">
          <button onClick={downloadBackup} disabled={backupBusy}>
            {backupBusy ? "Making backup…" : "Download backup"}
          </button>
        </div>
        <label>
          Restore a backup file
          <input
            type="file"
            accept=".zip,.dotbackup"
            onChange={(e) => {
              setRestoreFile(e.target.files?.[0] ?? null);
              setRestoreArmed(false);
            }}
          />
        </label>
        <label>
          Backup passphrase (only for an encrypted backup)
          <input
            type="password"
            value={restorePassphrase}
            onChange={(e) => setRestorePassphrase(e.target.value)}
            placeholder="Leave empty for a plain zip"
            autoComplete="off"
          />
        </label>
        <div className="row">
          <button
            className="danger"
            onClick={restoreBackup}
            disabled={restoring || !restoreFile}
          >
            {restoring
              ? "Restoring…"
              : restoreArmed
                ? "Click again to restore — this overwrites live data"
                : "Restore backup"}
          </button>
          {restoreArmed && !restoring && (
            <button className="ghost" onClick={() => setRestoreArmed(false)}>
              Cancel
            </button>
          )}
        </div>
        <span className="target">
          A restore is checked before anything is overwritten — a
          damaged or tampered backup is refused and your live data
          stays exactly as it is.
        </span>
      </div>

      <div className="card">
        <b>Notifications &amp; quiet hours</b>
        <span className="target">
          When a scheduled task or a download finishes, Dot tells you
          — a Windows toast when Dot is in the background, and a toast
          inside this window always.
        </span>
        <label>
          Notifications
          <span className="row" style={{ gap: 8 }}>
            <input
              type="checkbox"
              checked={notifyEnabled}
              onChange={(e) =>
                void saveNotificationSettings({
                  notifications_enabled: e.target.checked,
                })
              }
              disabled={quietSaving}
            />
            <span>
              {notifyEnabled
                ? "On — Dot tells you when finished work is done"
                : "Off — no toasts at all"}
            </span>
          </span>
        </label>
        <span className="target">
          Windows toasts:{" "}
          {notifyPermission === "allowed"
            ? "allowed — Dot can pop a Windows toast when it is in the background"
            : notifyPermission === "denied"
              ? "not allowed — in-app toasts only"
              : "not asked yet — Dot asks once, after the first long job finishes"}
        </span>
        {notifyPermission !== "unset" && (
          <div className="row">
            <button
              className="ghost"
              onClick={() =>
                void saveNotificationSettings({ permission: "allowed" })
              }
              disabled={quietSaving || notifyPermission === "allowed"}
            >
              Allow Windows toasts
            </button>
            <button
              className="ghost"
              onClick={() =>
                void saveNotificationSettings({ permission: "denied" })
              }
              disabled={quietSaving || notifyPermission === "denied"}
            >
              Don&apos;t allow
            </button>
          </div>
        )}
        {quietHours && (
          <>
            <label>
              Quiet hours
              <span className="row" style={{ gap: 8 }}>
                <input
                  type="checkbox"
                  checked={quietHours.enabled}
                  onChange={(e) =>
                    void saveQuietHours({ enabled: e.target.checked })
                  }
                  disabled={quietSaving}
                />
                <span>
                  {quietHours.enabled ? "On" : "Off"} — no toasts or
                  pings during quiet hours
                </span>
              </span>
            </label>
            <div className="row">
              <label>
                From
                <input
                  type="time"
                  value={quietHours.start}
                  onChange={(e) =>
                    void saveQuietHours({ start: e.target.value })
                  }
                  disabled={quietSaving || !quietHours.enabled}
                />
              </label>
              <label>
                To
                <input
                  type="time"
                  value={quietHours.end}
                  onChange={(e) =>
                    void saveQuietHours({ end: e.target.value })
                  }
                  disabled={quietSaving || !quietHours.enabled}
                />
              </label>
            </div>
            <span className="target">
              Default 22:00–08:00. An approval that waits is the one
              thing that breaks through quiet hours — it blocks
              Dot&apos;s work.
            </span>
          </>
        )}
        <div className="row">
          <button className="ghost" onClick={sendTestToast}>
            Send a test toast
          </button>
        </div>
      </div>

      <div className="card">
        <b>Model downloads</b>
        <span className="target">
          Model downloads pick up where they stopped — a pause, a
          crash, or a restart never starts a download from zero.
          Finished layers stay in Ollama.
        </span>
        {downloadsLoading ? (
          <p className="hint">Loading downloads…</p>
        ) : downloads.length === 0 ? (
          <p className="hint">No model downloads yet.</p>
        ) : (
          downloads.map((d) => (
            <div key={d.model} className="row" style={{ gap: 8 }}>
              <span className="target">
                <b>{d.model}</b> — {d.status} (
                {d.bytes_completed.toLocaleString()} /{" "}
                {d.bytes_total.toLocaleString()} bytes)
              </span>
              {d.status === "downloading" && (
                <>
                  <button
                    className="ghost"
                    onClick={() => void pauseDownload(d.model)}
                  >
                    Pause
                  </button>
                  <button
                    className="ghost"
                    onClick={() => void cancelDownload(d.model)}
                  >
                    Cancel
                  </button>
                </>
              )}
              {(d.status === "paused" ||
                d.status === "cancelled" ||
                d.status === "failed") && (
                <button
                  className="ghost"
                  onClick={() => void resumeDownload(d.model)}
                >
                  Resume
                </button>
              )}
            </div>
          ))
        )}
        <div className="row">
          <button className="ghost" onClick={refreshDownloads}>
            Refresh
          </button>
        </div>
      </div>
    </div>
  );
}
