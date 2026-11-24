import { useState } from "react";

interface LocalLogin {
  id: number;
  site: string;
  username: string;
  password: string;
  revealed: boolean;
}

/** Password Vault — PLANNED, not built. Logins stay masked by default
 * and are revealed only on the owner's action. Logins added here live
 * only in this browser session — Dot does not save them yet. No real
 * password is ever shown in a design: demo entries do not exist, and
 * only logins the owner types here can be revealed. */
export default function VaultPane() {
  const [logins, setLogins] = useState<LocalLogin[]>([]);
  const [site, setSite] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [nextId, setNextId] = useState(1);

  function add() {
    if (!site.trim() || !username.trim() || !password) return;
    setLogins((l) => [
      ...l,
      { id: nextId, site: site.trim(), username: username.trim(), password, revealed: false },
    ]);
    setNextId((n) => n + 1);
    setSite("");
    setUsername("");
    setPassword("");
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Clipboard unavailable — the value stays masked on screen.
    }
  }

  return (
    <div className="section-inner">
      <h2>Vault</h2>
      <p className="hint">
        Your logins, saved on this PC. Passwords stay masked until you
        reveal them.
      </p>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> The vault is not built yet. Logins
        added here live only in this browser session; Dot does not save
        them yet. Entries stay on this PC — nothing leaves it.
      </div>
      <div className="form">
        <input value={site} onChange={(e) => setSite(e.target.value)} placeholder="Site — e.g. gmail.com" />
        <input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="Username" />
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          autoComplete="new-password"
        />
        <button onClick={add} disabled={!site.trim() || !username.trim() || !password}>
          Add login
        </button>
      </div>
      {logins.length === 0 && (
        <div className="empty">No logins saved yet. Add one above.</div>
      )}
      {logins.map((l) => (
        <div key={l.id} className="card">
          <div className="vault-row">
            <div className="vault-meta">
              <b>{l.site}</b>
              <small>{l.username}</small>
              <small className="masked">
                {l.revealed ? l.password : "••••••••"}
              </small>
            </div>
          </div>
          <div className="row">
            <button
              className="ghost"
              onClick={() =>
                setLogins((all) =>
                  all.map((x) => (x.id === l.id ? { ...x, revealed: !x.revealed } : x)),
                )
              }
            >
              {l.revealed ? "Hide" : "Reveal"}
            </button>
            <button className="ghost" onClick={() => copy(l.password)}>
              Copy password
            </button>
            <button className="danger" onClick={() => setLogins((all) => all.filter((x) => x.id !== l.id))}>
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
