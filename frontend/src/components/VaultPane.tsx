import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type HelloStatus,
  type VaultLogin,
  type VaultNote,
  type VaultTotp,
} from "../api/client";
import EmptyState from "./EmptyState";

/** Password Vault — LIVE. Saved logins, stored encrypted on this PC
 * only; entries stay on this PC — nothing leaves it. Passwords are
 * shown MASKED only ("••••••••"): Dot never shows a password, not
 * even here, and never offers to reveal or copy one in v1. Delete is
 * a live delete, so it asks twice (v2 rule 4): "Delete this login?"
 * then "Pakka delete kar dun?" — only the second yes deletes.
 *
 * Lane F: two more vault kinds on the same key and the same rules —
 * TOTP authenticator entries (the secret is never shown; only the
 * current 6-digit code, on request) and secure notes (listings show
 * titles only; the body shows only when you open one). And when
 * Windows Hello is switched on for the vault (Profile → Windows
 * Hello), the whole vault locks until the fingerprint / PIN prompt
 * passes — locked, it shows nothing at all. */
export default function VaultPane() {
  const [logins, setLogins] = useState<VaultLogin[]>([]);
  const [site, setSite] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmingId, setConfirmingId] = useState<number | null>(null);
  // Empty-state kinds (spec 9b): never "No logins" while loading,
  // and a failed load gets the error kind with Retry.
  const [loaded, setLoaded] = useState(false);
  const loadedRef = useRef(false);
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);

  // Windows Hello lock state (lane F).
  const [hello, setHello] = useState<HelloStatus | null>(null);
  const [unlocking, setUnlocking] = useState(false);

  // TOTP (lane F).
  const [totps, setTotps] = useState<VaultTotp[]>([]);
  const [totpSite, setTotpSite] = useState("");
  const [totpUser, setTotpUser] = useState("");
  const [totpSecret, setTotpSecret] = useState("");
  const [totpConfirmingId, setTotpConfirmingId] = useState<number | null>(
    null,
  );
  const [shownCode, setShownCode] = useState<{
    id: number;
    code: string;
    expiresAt: number;
  } | null>(null);
  // Re-render once a second while a code is shown, so the countdown
  // ticks. Kept separate from the code itself on purpose.
  const [, setTick] = useState(0);

  // Secure notes (lane F).
  const [notes, setNotes] = useState<VaultNote[]>([]);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteBody, setNoteBody] = useState("");
  const [openNote, setOpenNote] = useState<VaultNote | null>(null);
  const [noteConfirmingId, setNoteConfirmingId] = useState<number | null>(
    null,
  );

  const refreshHello = useCallback(() => {
    api.hello
      .status()
      .then(setHello)
      .catch(() => setHello(null));
  }, []);

  const refresh = useCallback(() => {
    api.vault
      .list()
      .then((d) => {
        setLogins(d.logins);
        if (d.logins.length > 0) setHadItems(true);
        setLoadError("");
        loadedRef.current = true;
        setLoaded(true);
      })
      .catch((e) => {
        if (!loadedRef.current) setLoadError(String(e));
        else setError(String(e));
      });
    api.vault.totp
      .list()
      .then((d) => setTotps(d.totp))
      .catch(() => {});
    api.vault.notes
      .list()
      .then((d) => setNotes(d.notes))
      .catch(() => {});
  }, []);

  useEffect(() => {
    refreshHello();
    refresh();
  }, [refresh, refreshHello]);

  // TOTP countdown: once a second, either tick the display or fetch
  // a fresh code when the 30-second step has rolled over.
  useEffect(() => {
    if (!shownCode) return;
    const id = shownCode.id;
    const t = setInterval(() => {
      if (Date.now() >= shownCode.expiresAt) {
        api.vault.totp
          .code(id)
          .then((c) =>
            setShownCode({
              id,
              code: c.code,
              expiresAt: Date.now() + c.seconds_remaining * 1000,
            }),
          )
          .catch(() => setShownCode(null));
      } else {
        setTick((x) => x + 1);
      }
    }, 1000);
    return () => clearInterval(t);
  }, [shownCode]);

  async function unlock() {
    setError("");
    setUnlocking(true);
    try {
      const verified = await api.hello.verify("vault");
      if (!verified.ok || !verified.token) {
        setError(
          verified.error ||
            "Windows Hello check did not pass — the vault stays locked.",
        );
        return;
      }
      const r = await api.hello.unlockVault(verified.token);
      if (!r.ok) {
        setError(r.error || "Could not unlock the vault.");
        return;
      }
      refreshHello();
      refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setUnlocking(false);
    }
  }

  async function lock() {
    setError("");
    try {
      await api.hello.lockVault();
      setShownCode(null);
      setOpenNote(null);
      refreshHello();
      setLogins([]);
      setTotps([]);
      setNotes([]);
    } catch (e) {
      setError(String(e));
    }
  }

  async function add() {
    if (!site.trim() || !username.trim() || !password || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.vault.create(site.trim(), username.trim(), password);
      if (!r.ok) setError(r.error || "Could not save the login.");
      else {
        setSite("");
        setUsername("");
        setPassword("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: number) {
    setError("");
    try {
      const r = await api.vault.remove(id, true, true);
      if (!r.ok) setError(r.error || "Could not delete the login.");
      else {
        setConfirmingId(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function addTotp() {
    if (!totpSite.trim() || !totpUser.trim() || !totpSecret.trim() || busy)
      return;
    setBusy(true);
    setError("");
    try {
      const r = await api.vault.totp.create(
        totpSite.trim(),
        totpUser.trim(),
        totpSecret.trim(),
      );
      if (!r.ok) setError(r.error || "Could not save the TOTP entry.");
      else {
        setTotpSite("");
        setTotpUser("");
        setTotpSecret("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function showCode(id: number) {
    setError("");
    try {
      const c = await api.vault.totp.code(id);
      setShownCode({
        id,
        code: c.code,
        expiresAt: Date.now() + c.seconds_remaining * 1000,
      });
    } catch (e) {
      setError(String(e));
    }
  }

  async function removeTotp(id: number) {
    setError("");
    try {
      const r = await api.vault.totp.remove(id, true, true);
      if (!r.ok) setError(r.error || "Could not delete the TOTP entry.");
      else {
        setTotpConfirmingId(null);
        if (shownCode?.id === id) setShownCode(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function addNote() {
    if (!noteTitle.trim() || !noteBody || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.vault.notes.create(noteTitle.trim(), noteBody);
      if (!r.ok) setError(r.error || "Could not save the note.");
      else {
        setNoteTitle("");
        setNoteBody("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function openNoteById(id: number) {
    setError("");
    try {
      const r = await api.vault.notes.get(id);
      setOpenNote(r.note);
    } catch (e) {
      setError(String(e));
    }
  }

  async function removeNote(id: number) {
    setError("");
    try {
      const r = await api.vault.notes.remove(id, true, true);
      if (!r.ok) setError(r.error || "Could not delete the note.");
      else {
        setNoteConfirmingId(null);
        if (openNote?.id === id) setOpenNote(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  if (hello?.vault_locked) {
    return (
      <div className="section-inner">
        <h2>Vault</h2>
        <p className="hint">
          Your logins, saved encrypted on this PC — nothing leaves it.
        </p>
        {error && <p className="error">{error}</p>}
        <div className="card">
          <b>The vault is locked</b>
          <span className="target">
            Windows Hello is switched on for the vault. Unlock with your
            fingerprint or PIN to see your logins — Dot shows nothing
            until the check passes.
          </span>
          <div className="row">
            <button onClick={unlock} disabled={unlocking}>
              {unlocking ? "Checking…" : "Unlock with Windows Hello"}
            </button>
          </div>
          <p className="hint" style={{ marginBottom: 0 }}>
            {hello.available
              ? "The system prompt appears next — Dot never sees your fingerprint or PIN."
              : hello.available_reason}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="section-inner">
      <h2>Vault</h2>
      <p className="hint">
        Your logins, saved encrypted on this PC — nothing leaves it.
        Passwords stay masked, always: Dot never shows a password, not
        even here.
      </p>
      {hello?.hello_vault && (
        <div className="row">
          <button className="ghost" onClick={lock}>
            Lock the vault
          </button>
          <span className="hint" style={{ marginBottom: 0 }}>
            Unlocked by Windows Hello — locks again when you lock it or
            restart Dot.
          </span>
        </div>
      )}
      {error && <p className="error">{error}</p>}
      <div className="form">
        <input id="new-vault-site" value={site} onChange={(e) => setSite(e.target.value)} placeholder="Site — e.g. gmail.com" />
        <input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="Username" />
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          autoComplete="new-password"
        />
        <button onClick={add} disabled={!site.trim() || !username.trim() || !password || busy}>
          Add login
        </button>
      </div>
      {!loaded && !loadError && <p className="hint">Loading…</p>}
      {loadError && (
        <EmptyState
          kind="error"
          title="Couldn’t load the vault."
          body={`The list failed to load (${loadError}). No login was deleted — try again.`}
          onRetry={refresh}
        />
      )}
      {!loadError &&
        loaded &&
        logins.length === 0 &&
        (hadItems ? (
          <EmptyState
            kind="cleared"
            title="No logins left."
            body="You deleted the last login. Add a new one above."
            actionLabel="Add a login"
            onAction={() => {
              document.getElementById("new-vault-site")?.focus();
            }}
          />
        ) : (
          <EmptyState
            kind="first-use"
            title="No logins saved yet."
            body="Add your first login above — it is stored encrypted on this PC, and the password stays masked, always."
            actionLabel="Add your first login"
            onAction={() => {
              document.getElementById("new-vault-site")?.focus();
            }}
          />
        ))}
      {logins.map((l) => (
        <div key={l.id} className="card">
          <div className="vault-row">
            <div className="vault-meta">
              <b>{l.site}</b>
              <small>{l.username}</small>
              <small className="masked">{l.password_masked}</small>
            </div>
          </div>
          {confirmingId === l.id ? (
            <div className="row">
              <span>
                <b>Delete this login?</b> Pakka delete kar dun?
              </span>
              <button className="danger" onClick={() => remove(l.id)}>
                Yes, delete
              </button>
              <button className="ghost" onClick={() => setConfirmingId(null)}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button className="danger" onClick={() => setConfirmingId(l.id)}>
                Delete
              </button>
            </div>
          )}
        </div>
      ))}

      <h3 style={{ marginTop: 24, marginBottom: 8, fontSize: 15 }}>
        Authenticator codes (TOTP)
      </h3>
      <p className="hint">
        Two-factor codes, like an authenticator app. Paste the secret
        from the site&apos;s 2FA setup (the text under its QR code) —
        the secret itself is never shown again, only the current
        6-digit code.
      </p>
      <div className="form">
        <input value={totpSite} onChange={(e) => setTotpSite(e.target.value)} placeholder="Site — e.g. github.com" />
        <input value={totpUser} onChange={(e) => setTotpUser(e.target.value)} placeholder="Username" />
        <input
          value={totpSecret}
          onChange={(e) => setTotpSecret(e.target.value)}
          placeholder="TOTP secret (base32)"
          autoComplete="off"
        />
        <button
          onClick={addTotp}
          disabled={
            !totpSite.trim() || !totpUser.trim() || !totpSecret.trim() || busy
          }
        >
          Add authenticator
        </button>
      </div>
      {totps.length === 0 && (
        <div className="empty">No authenticator entries yet.</div>
      )}
      {totps.map((t) => (
        <div key={t.id} className="card">
          <div className="vault-row">
            <div className="vault-meta">
              <b>{t.site}</b>
              <small>{t.username}</small>
              {shownCode?.id === t.id && (
                <small>
                  Code: <b>{shownCode.code}</b> · changes in{" "}
                  {Math.max(
                    0,
                    Math.ceil((shownCode.expiresAt - Date.now()) / 1000),
                  )}
                  s
                </small>
              )}
            </div>
          </div>
          <div className="row">
            <button onClick={() => showCode(t.id)}>Show code</button>
            {totpConfirmingId === t.id ? (
              <>
                <span>
                  <b>Delete this entry?</b> Pakka delete kar dun?
                </span>
                <button className="danger" onClick={() => removeTotp(t.id)}>
                  Yes, delete
                </button>
                <button
                  className="ghost"
                  onClick={() => setTotpConfirmingId(null)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                className="danger"
                onClick={() => setTotpConfirmingId(t.id)}
              >
                Delete
              </button>
            )}
          </div>
        </div>
      ))}

      <h3 style={{ marginTop: 24, marginBottom: 8, fontSize: 15 }}>
        Secure notes
      </h3>
      <p className="hint">
        Private notes, encrypted like a login. The list shows titles
        only — a note&apos;s text shows only when you open it.
      </p>
      <div className="form">
        <input value={noteTitle} onChange={(e) => setNoteTitle(e.target.value)} placeholder="Title — e.g. Recovery codes" />
        <textarea
          value={noteBody}
          onChange={(e) => setNoteBody(e.target.value)}
          placeholder="Note text (encrypted)"
          rows={3}
        />
        <button
          onClick={addNote}
          disabled={!noteTitle.trim() || !noteBody || busy}
        >
          Add note
        </button>
      </div>
      {notes.length === 0 && (
        <div className="empty">No secure notes yet.</div>
      )}
      {notes.map((n) => (
        <div key={n.id} className="card">
          <div className="vault-row">
            <div className="vault-meta">
              <b>{n.title}</b>
              {openNote?.id === n.id && <small>{openNote.body}</small>}
            </div>
          </div>
          <div className="row">
            {openNote?.id === n.id ? (
              <button className="ghost" onClick={() => setOpenNote(null)}>
                Hide
              </button>
            ) : (
              <button onClick={() => openNoteById(n.id)}>Open</button>
            )}
            {noteConfirmingId === n.id ? (
              <>
                <span>
                  <b>Delete this note?</b> Pakka delete kar dun?
                </span>
                <button className="danger" onClick={() => removeNote(n.id)}>
                  Yes, delete
                </button>
                <button
                  className="ghost"
                  onClick={() => setNoteConfirmingId(null)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                className="danger"
                onClick={() => setNoteConfirmingId(n.id)}
              >
                Delete
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}
