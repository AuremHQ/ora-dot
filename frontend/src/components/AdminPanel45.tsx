// Phase 4 admin panel (standalone component, not yet wired into App —
// Phase 0-3 lanes own App.tsx right now; integration note in
// docs/phase45-admin-backup-hardening.md). No colours are defined here:
// it inherits the app theme exactly as-is.
import { useEffect, useState } from "react";

type BackupStatus = {
  configured: boolean; backups: number; latest: string | null;
  retention_days: number; last_error?: string; delete_semantics?: string;
};
type ChatMessage = { role: string; text: string };

type AdminUser = {
  user_id: string; email: string; role: string; status: string;
  quota_bytes: number; used_bytes: number; active_sessions: number;
  usage: { requests: number; tokens: number };
};

function csrf(): string {
  const m = document.cookie.match(/(?:^|; )od_csrf=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : "";
}

async function post(path: string, body: unknown = {}) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

export default function AdminPanel45() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [disclosure, setDisclosure] = useState("");
  const [error, setError] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [notice, setNotice] = useState("");
  const [backup, setBackup] = useState<BackupStatus | null>(null);

  const load = () =>
    fetch("/api/admin45/users")
      .then((r) => r.json())
      .then((d) => {
        if (d.error) throw new Error(d.error);
        setUsers(d.users); setDisclosure(d.chat_disclosure || "");
      })
      .catch((e) => setError(String(e.message || e)));

  useEffect(() => {
    load();
    fetch("/api/admin45/backup-status").then((r) => r.json())
      .then(setBackup).catch(() => setBackup(null));
  }, []);

  const act = (fn: () => Promise<unknown>, msg: string) =>
    fn().then(() => { setNotice(msg); setError(""); load(); })
        .catch((e) => setError(String(e.message || e)));

  // Chat is NOT shown in this panel by default (logs + usage only).
  // Opening a user's chats is a separate explicit action: reason +
  // disclosure acknowledgement, audited server-side before it returns.
  const openChat = (u: AdminUser) => {
    const reason = window.prompt(
      `Reason for opening ${u.email}'s chats (recorded in audit log):`);
    if (!reason) return;
    if (!window.confirm(disclosure + "\n\nContinue?")) return;
    act(() => post(`/api/admin45/users/${u.user_id}/chat`,
                   { reason, disclosure_ack: true })
              .then((d) => window.alert(
                d.messages.map((m: ChatMessage) => `${m.role}: ${m.text}`).join("\n")
                || "(no messages)")),
        "Chat access recorded in audit log.");
  };

  return (
    <section>
      <h2>Admin — users</h2>
      {/* Device pairing != invite: paired device = owner-level full
          access. Users must always come in by member invite, never
          by pairing — that mistake is silent. */}
      <p role="note">⚠️ Device pairing = owner access. Always send
        a new user a member invite from here — never make anyone's
        phone a paired device.</p>
      {error && <p role="alert">{error}</p>}
      {notice && <p>{notice}</p>}
      <form onSubmit={(e) => { e.preventDefault();
        act(() => post("/api/admin45/users/invite", { email: inviteEmail })
          .then((d) => window.alert(
                    `Invite link (shown once, 24h, one-time):\n` +
                    `${window.location.origin}/invite#token=${d.invite_token}`)),
          "Invite created."); }}>
        <input value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)}
               placeholder="invite email" type="email" required />
        <button type="submit">Invite</button>
      </form>
      <table>
        <thead><tr><th>Email</th><th>Role</th><th>Status</th><th>Sessions</th>
          <th>Usage</th><th>Quota</th><th>Actions</th></tr></thead>
        <tbody>
          {users.map((u) => (
            <tr key={u.user_id}>
              <td>{u.email}</td><td>{u.role}</td><td>{u.status}</td>
              <td>{u.active_sessions}</td>
              <td>{u.usage.requests} req / {u.usage.tokens} tok</td>
              <td>{u.used_bytes} / {u.quota_bytes || "—"} B</td>
              <td>
                {u.status === "active"
                  ? <button onClick={() => act(
                      () => post(`/api/admin45/users/${u.user_id}/suspend`),
                      "Suspended; live sessions revoked.")}>Suspend</button>
                  : <button onClick={() => act(
                      () => post(`/api/admin45/users/${u.user_id}/unsuspend`),
                      "Unsuspended.")}>Unsuspend</button>}
                <button onClick={() => act(
                  () => post(`/api/admin45/users/${u.user_id}/reset-password`)
                    .then((d) => window.alert(
                      `Reset token (shown once): ${d.reset_token}`)),
                  "Reset token created; sessions revoked.")}>Reset password</button>
                <button onClick={() => act(
                  () => fetch(`/api/admin45/users/${u.user_id}/export`)
                    .then((r) => r.json())
                    .then((d) => { if (d.error) throw new Error(d.error);
                      window.alert(`Export ${d.export_id}\nsha256 ${d.sha256}`); }),
                  "Export recorded. Delete is now allowed.")}>Export</button>
                <button onClick={() => {
                  if (window.confirm(
                    `Delete ${u.email}? Export must exist first. Live data ` +
                    `is wiped now; backup copies age out within 30 days.`))
                    act(() => post(`/api/admin45/users/${u.user_id}/delete`,
                                   { confirm: true }), "User deleted.");
                }}>Delete</button>
                <button onClick={() => openChat(u)}>Open chats…</button>
              </td>
            </tr>))}
        </tbody>
      </table>
      {backup && (
        <p role="note">
          Encrypted backup: {backup.configured
            ? `${backup.backups} backup(s), latest ${backup.latest || "none yet"}, ` +
              `${backup.retention_days}-day retention`
            : "no passphrase is set — run multiuser_backup " +
              "set-passphrase on the PC; until then no daily backup is made"}
          {backup.last_error ? ` (last error: ${backup.last_error})` : ""}
          <br />{backup.delete_semantics}
        </p>
      )}
      <p>{disclosure}</p>
      <p>
        <a href="/api/admin45/logs/export?format=csv">Export logs (CSV)</a>{" "}
        <a href="/api/admin45/logs/export?format=json">Export logs (JSON)</a>
      </p>
    </section>
  );
}
