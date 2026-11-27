import { useCallback, useEffect, useRef, useState } from "react";
import { api, type VaultLogin } from "../api/client";
import EmptyState from "./EmptyState";

/** Password Vault — LIVE. Saved logins, stored encrypted on this PC
 * only; entries stay on this PC — nothing leaves it. Passwords are
 * shown MASKED only ("••••••••"): Dot never shows a password, not
 * even here, and never offers to reveal or copy one in v1. Delete is
 * a live delete, so it asks twice (v2 rule 4): "Delete this login?"
 * then "Pakka delete kar dun?" — only the second yes deletes. */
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
  }, []);

  useEffect(() => refresh(), [refresh]);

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

  return (
    <div className="section-inner">
      <h2>Vault</h2>
      <p className="hint">
        Your logins, saved encrypted on this PC — nothing leaves it.
        Passwords stay masked, always: Dot never shows a password, not
        even here.
      </p>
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
    </div>
  );
}
