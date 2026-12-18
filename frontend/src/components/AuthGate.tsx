// G3 — login / invite-claim / reset page. It runs inside the app
// shell (/login, /invite, /reset — access.py shell allowlist); the
// data routes stay gated as before. No colour is defined: the app
// theme is inherited (colours rule).
//
// - Invite link: /invite#token=... (fragment, never reaches the server)
// - Reset link:  /reset#token=...
// - Token stripped from the URL at once, never in storage.
// - The error message is generic (the server's is generic too) —
//   this page never says whether a name exists or not.
// - If no owner is set it says so plainly: run the bootstrap on
//   the PC; an owner is never created from here.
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
      setError("Use a password of at least 10 characters.");
      return;
    }
    if (mode !== "login" && password !== confirm) {
      setError("The two passwords do not match.");
      return;
    }
    if (mode !== "login" && !token) {
      setError(
        mode === "invite"
          ? "The invite link is incomplete — open the full link the owner sent."
          : "The reset link is incomplete — open the full link the owner sent.",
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
        setNotice("Password changed. Now log in with the new password.");
        window.history.replaceState(null, "", "/login");
        setTimeout(() => window.location.assign("/login"), 800);
      }
    } catch (err) {
      // The server gives a generic error; show that, nothing more.
      setError(
        err instanceof Error
          ? err.message
          : "Something went wrong — please try again.",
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
          You are logged in as {user.name} ({user.role}).
        </p>
        <button type="button" onClick={goHome}>
          Open Dot
        </button>
      </main>
    );
  }

  const title =
    mode === "invite"
      ? "Accept the invite"
      : mode === "reset"
        ? "Set a new password"
        : "Ora Dot — login";

  return (
    <main>
      <h1>{title}</h1>
      {ownerExists === false && (
        <p role="note">
          No owner account is set up yet. The owner must run this
          on their PC:{" "}
          <code>
            python -m ora_dot.auth_v2.cli --db &lt;data_dir&gt;/ora.sqlite3
            bootstrap-owner
          </code>
          . An owner account cannot be created from here.
        </p>
      )}
      {mode === "invite" && (
        <p>
          Set your name and password. After this you will see only
          your own Dot — your chats, your notes. The owner can see
          usage/logs from the admin panel, and if needed can also
          open chats, which is written in the audit log.
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {notice && <p>{notice}</p>}
      <form onSubmit={submit}>
        {mode !== "reset" && (
          <label>
            Name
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
          {mode === "login" ? "Password" : "New password (10+ characters)"}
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
            Password again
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
            ? "Wait…"
            : mode === "invite"
              ? "Create account"
              : mode === "reset"
                ? "Set password"
                : "Login"}
        </button>
      </form>
      {mode !== "login" && (
        <p>
          <a href="/login">Already have an account? Log in</a>
        </p>
      )}
      {mode === "login" && (
        <p>
          Accounts are created by invite — ask the owner for an
          invite link. If you forgot your password, the owner will
          give you a reset link (it works for 30 minutes).
        </p>
      )}
    </main>
  );
}
