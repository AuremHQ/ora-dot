// G3 — login / invite-claim / reset page. App shell ke andar chalta
// hai (/login, /invite, /reset — access.py shell allowlist), data
// routes pehle jaise gated hain. Koi colour define nahi hota: app
// theme inherit hota hai (colours rule).
//
// - Invite link: /invite#token=... (fragment, server tak nahi jata)
// - Reset link:  /reset#token=...
// - Token URL se turant strip, storage me kabhi nahi.
// - Galti ka message generic hai (server bhi generic deta hai) —
//   naam hai ya nahi, ye page kabhi nahi batata.
// - Owner set nahi hai to saaf bolta hai: PC par bootstrap chalao,
//   yahan se owner kabhi nahi banta.
import { useEffect, useState } from "react";
import {
  bootstrapStatus,
  claimInvite,
  confirmReset,
  login,
  me,
  takeTokenFromUrl,
  type AuthUser,
} from "../api/auth";

type Mode = "login" | "invite" | "reset";

function modeFromPath(): Mode {
  if (window.location.pathname === "/invite") return "invite";
  if (window.location.pathname === "/reset") return "reset";
  return "login";
}

export default function AuthGate() {
  const [mode] = useState<Mode>(modeFromPath);
  const [token, setToken] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [ownerExists, setOwnerExists] = useState<boolean | null>(null);
  const [user, setUser] = useState<AuthUser | null>(null);

  useEffect(() => {
    setToken(takeTokenFromUrl());
    bootstrapStatus()
      .then((s) => setOwnerExists(s.owner_exists))
      .catch(() => setOwnerExists(null));
    me().then(setUser).catch(() => setUser(null));
  }, []);

  const goHome = () => {
    window.location.assign("/");
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setNotice("");
    if (mode !== "login" && password.length < 10) {
      setError("Password kam-se-kam 10 character ka rakho.");
      return;
    }
    if (mode !== "login" && password !== confirm) {
      setError("Dono password match nahi hue.");
      return;
    }
    if (mode !== "login" && !token) {
      setError(
        mode === "invite"
          ? "Invite link adhoora hai — poora link kholo jo owner ne bheja tha."
          : "Reset link adhoora hai — poora link kholo jo owner ne bheja tha.",
      );
      return;
    }
    setBusy(true);
    try {
      if (mode === "login") {
        await login(name.trim(), password);
        goHome();
      } else if (mode === "invite") {
        await claimInvite(token, name.trim(), password);
        setToken("");
        goHome();
      } else {
        await confirmReset(token, password);
        setToken("");
        setNotice("Password badal gaya. Ab naye password se login karo.");
        window.history.replaceState(null, "", "/login");
        setTimeout(() => window.location.assign("/login"), 800);
      }
    } catch (err) {
      // Server generic error deta hai; wahi dikhao, zyada nahi.
      setError(
        err instanceof Error
          ? err.message
          : "Kuch gadbad hui — dobara try karo.",
      );
    } finally {
      setBusy(false);
      setPassword("");
      setConfirm("");
    }
  };

  if (user) {
    return (
      <main>
        <h1>Ora Dot</h1>
        <p>
          Tum {user.name} ke naam se login ho ({user.role}).
        </p>
        <button type="button" onClick={goHome}>
          Dot kholo
        </button>
      </main>
    );
  }

  const title =
    mode === "invite"
      ? "Invite accept karo"
      : mode === "reset"
        ? "Naya password set karo"
        : "Ora Dot — login";

  return (
    <main>
      <h1>{title}</h1>
      {ownerExists === false && (
        <p role="note">
          Owner account abhi set nahi hai. Owner ko apne PC par ye
          chalana hoga:{" "}
          <code>
            python -m ora_dot.auth_v2.cli --db &lt;data_dir&gt;/ora.sqlite3
            bootstrap-owner
          </code>
          . Yahan se owner account nahi banta.
        </p>
      )}
      {mode === "invite" && (
        <p>
          Apna naam aur password set karo. Iske baad tumhe sirf apna
          Dot dikhega — apni chats, apne notes. Owner admin panel se
          usage/logs dekh sakta hai, aur zaroorat par chat bhi khol
          sakta hai jo audit log me likha jata hai.
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {notice && <p>{notice}</p>}
      <form onSubmit={submit}>
        {mode !== "reset" && (
          <label>
            Naam
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoComplete="username"
              required
              maxLength={80}
            />
          </label>
        )}
        <label>
          {mode === "login" ? "Password" : "Naya password (10+ character)"}
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={
              mode === "login" ? "current-password" : "new-password"
            }
            required
            minLength={mode === "login" ? undefined : 10}
          />
        </label>
        {mode !== "login" && (
          <label>
            Password dobara
            <input
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              required
              minLength={10}
            />
          </label>
        )}
        <button type="submit" disabled={busy}>
          {busy
            ? "Ruko…"
            : mode === "invite"
              ? "Account banao"
              : mode === "reset"
                ? "Password set karo"
                : "Login"}
        </button>
      </form>
      {mode !== "login" && (
        <p>
          <a href="/login">Pehle se account hai? Login karo</a>
        </p>
      )}
      {mode === "login" && (
        <p>
          Account invite se banta hai — owner se invite link maango.
          Password bhool gaye ho to owner reset link dega (30 minute
          chalta hai).
        </p>
      )}
    </main>
  );
}
