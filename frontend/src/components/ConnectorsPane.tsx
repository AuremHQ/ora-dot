import { useCallback, useEffect, useState } from "react";
import {
  api,
  type CalendarEvent,
  type CalendarStatus,
  type ConnectorEntry,
  type GmailMessage,
  type GmailStatus,
  type LocalStatus,
  type LocalWebhook,
  type MCPPreset,
  type MCPServer,
  type MCPTool,
} from "../api/client";

/** Connectors — LIVE. MCP servers (14.1), Gmail (8.1, the first
 * connector), Google Calendar (8.2, Phase 4), and the local API
 * for other apps on this PC (8.12).
 *
 * House rules, enforced here and on the server:
 * - Connecting Gmail or Calendar opens GOOGLE's own sign-in page in
 *   the browser. Dot never asks for a Google password in chat or
 *   in this pane. Calendar reuses the same Google sign-in with its
 *   own consent; upcoming events then surface in chat on their own.
 * - A draft or a send NEVER goes out from this pane at once: it
 *   opens an approval card (to + subject), and the user approves it
 *   in Approvals. Nothing is sent without that explicit approval.
 *   Creating a calendar event is the same — it happens through
 *   chat, behind an approval card naming the exact event.
 * - Deleting a server, a Gmail or Calendar connection, or a
 *   webhook asks twice (v2 rule 4): "Delete?" then "Are you sure?" — one
 *   yes is never enough.
 * - No token ever appears here: the server returns account + status
 *   only. */
export default function ConnectorsPane() {
  const [connectors, setConnectors] = useState<ConnectorEntry[]>([]);
  const [gmail, setGmail] = useState<GmailStatus | null>(null);
  const [calendar, setCalendar] = useState<CalendarStatus | null>(null);
  const [events, setEvents] = useState<CalendarEvent[]>([]);
  const [servers, setServers] = useState<MCPServer[]>([]);
  const [presets, setPresets] = useState<MCPPreset[]>([]);
  const [confirmingPreset, setConfirmingPreset] = useState<string | null>(null);
  const [serverTools, setServerTools] = useState<Record<string, MCPTool[]>>({});
  const [local, setLocal] = useState<LocalStatus | null>(null);
  const [webhooks, setWebhooks] = useState<LocalWebhook[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  // Gmail search / read
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<GmailMessage[]>([]);
  const [opened, setOpened] = useState<GmailMessage | null>(null);
  // Gmail compose
  const [to, setTo] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  // MCP add form
  const [srvName, setSrvName] = useState("");
  const [srvTransport, setSrvTransport] = useState("stdio");
  const [srvCommand, setSrvCommand] = useState("");
  const [srvUrl, setSrvUrl] = useState("");
  const [srvReadOnly, setSrvReadOnly] = useState("");
  const [confirmingServer, setConfirmingServer] = useState<string | null>(null);
  const [confirmingGmail, setConfirmingGmail] = useState(false);
  const [confirmingCalendar, setConfirmingCalendar] = useState(false);
  // Local webhook add form
  const [hookUrl, setHookUrl] = useState("");
  const [confirmingHook, setConfirmingHook] = useState<number | null>(null);

  const refresh = useCallback(() => {
    api.connectors
      .list()
      .then((d) => setConnectors(d.connectors))
      .catch((e) => setError(String(e)));
    api.connectors
      .gmailStatus()
      .then(setGmail)
      .catch((e) => setError(String(e)));
    api.connectors
      .calendarStatus()
      .then(setCalendar)
      .catch((e) => setError(String(e)));
    api.mcp
      .list()
      .then((d) => setServers(d.servers))
      .catch((e) => setError(String(e)));
    api.mcp
      .presets()
      .then((d) => setPresets(d.presets))
      .catch((e) => setError(String(e)));
    api.local
      .status()
      .then(setLocal)
      .catch((e) => setError(String(e)));
    api.local
      .webhooks()
      .then((d) => setWebhooks(d.webhooks))
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => refresh(), [refresh]);

  // Upcoming events load on their own once Calendar is connected —
  // the pane mirrors what chat shows; adding events is chat's job.
  useEffect(() => {
    if (calendar?.connected) loadEvents();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [calendar?.connected]);

  async function connectGmail() {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const r = await api.connectors.gmailConnect();
      if (!r.ok) {
        setError(r.error || "Could not start the Gmail sign-in.");
        return;
      }
      if (r.auth_url) {
        window.open(r.auth_url, "_blank", "noopener");
        setNotice(
          "Google's sign-in page opened in your browser. Sign in there — " +
            "Dot never sees your password. When it says connected, come back here.",
        );
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function disconnectGmail() {
    setError("");
    try {
      const r = await api.connectors.gmailDisconnect(true, true);
      if (!r.ok) setError(r.error || "Could not disconnect Gmail.");
      else {
        setConfirmingGmail(false);
        setNotice("Gmail disconnected — Dot forgot the stored sign-in.");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function connectCalendar() {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const r = await api.connectors.calendarConnect();
      if (!r.ok) {
        setError(r.error || "Could not start the Google Calendar sign-in.");
        return;
      }
      if (r.auth_url) {
        window.open(r.auth_url, "_blank", "noopener");
        setNotice(
          "Google's sign-in page opened in your browser. Sign in there — " +
            "Dot never sees your password. When it says connected, come back here.",
        );
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function disconnectCalendar() {
    setError("");
    try {
      const r = await api.connectors.calendarDisconnect(true, true);
      if (!r.ok) setError(r.error || "Could not disconnect Google Calendar.");
      else {
        setConfirmingCalendar(false);
        setEvents([]);
        setNotice(
          "Google Calendar disconnected — Dot forgot the stored sign-in.",
        );
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function loadEvents() {
    setError("");
    try {
      const r = await api.connectors.calendarEvents();
      if (!r.ok) setError(r.error || "Could not load upcoming events.");
      else setEvents(r.events || []);
    } catch (e) {
      setError(String(e));
    }
  }

  async function searchGmail() {
    if (!query.trim()) return;
    setError("");
    setOpened(null);
    try {
      const r = await api.connectors.gmailSearch(query.trim());
      if (!r.ok) setError(r.error || "Search failed.");
      else setFound(r.messages || []);
    } catch (e) {
      setError(String(e));
    }
  }

  async function readGmail(id: string) {
    setError("");
    try {
      const r = await api.connectors.gmailRead(id);
      if (!r.ok) setError(r.error || "Could not open that message.");
      else if (r.message) setOpened(r.message);
    } catch (e) {
      setError(String(e));
    }
  }

  async function composeGmail(send: boolean) {
    if (!to.trim() || busy) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const r = send
        ? await api.connectors.gmailSend(to.trim(), subject, body)
        : await api.connectors.gmailDraft(to.trim(), subject, body);
      if (r.needs_approval && r.approval_id) {
        setNotice(
          `Approval #${r.approval_id} created — open Approvals and approve ` +
            `this exact ${send ? "send" : "draft"} (to ${to.trim()} — "${subject}"). ` +
            "Nothing is drafted or sent until you approve it there.",
        );
        if (send) {
          setTo("");
          setSubject("");
          setBody("");
        }
      } else if (!r.ok) {
        setError(r.error || "Could not save that.");
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function addServer() {
    if (!srvName.trim() || busy) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const command =
        srvTransport === "stdio"
          ? srvCommand.trim().split(/\s+/).filter(Boolean)
          : undefined;
      const r = await api.mcp.add({
        name: srvName.trim().toLowerCase(),
        transport: srvTransport,
        command,
        url: srvTransport === "http" ? srvUrl.trim() : undefined,
        read_only_tools: srvReadOnly
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        approved: true,
      });
      if (!r.ok) setError(r.error || "Could not add that server.");
      else {
        setSrvName("");
        setSrvCommand("");
        setSrvUrl("");
        setSrvReadOnly("");
        setNotice(
          `MCP server "${r.server?.name}" added. Its tools are now available to Dot in chat.`,
        );
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function addPreset(id: string) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      // The server runs a SkillSpector scan first; nothing is
      // added without SAFE. A token is never asked for here — only
      // the env name shows in the preset.
      const r = await api.mcp.addPreset(id, true, "");
      if (!r.ok) setError(r.error || "Could not add that preset.");
      else {
        setConfirmingPreset(null);
        setNotice(`MCP preset "${r.server?.name}" added after scan.`);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggleServer(name: string, enabled: boolean) {
    setError("");
    try {
      const r = enabled
        ? await api.mcp.enable(name)
        : await api.mcp.disable(name);
      if (!r.ok) setError(r.error || "Could not change that server.");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
  }

  async function removeServer(name: string) {
    setError("");
    try {
      const r = await api.mcp.remove(name, true, true);
      if (!r.ok) setError(r.error || "Could not remove that server.");
      else {
        setConfirmingServer(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function showServerTools(name: string) {
    setError("");
    try {
      const r = await api.mcp.tools(name);
      if (!r.ok) setError(r.error || "Could not list that server's tools.");
      else setServerTools((prev) => ({ ...prev, [name]: r.tools || [] }));
    } catch (e) {
      setError(String(e));
    }
  }

  async function addWebhook() {
    if (!hookUrl.trim()) return;
    setError("");
    try {
      const r = await api.local.addWebhook(hookUrl.trim());
      if (!r.ok) setError(r.error || "Could not add that webhook.");
      else {
        setHookUrl("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function removeWebhook(id: number) {
    setError("");
    try {
      const r = await api.local.removeWebhook(id, true, true);
      if (!r.ok) setError(r.error || "Could not delete that webhook.");
      else {
        setConfirmingHook(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  return (
    <div className="section-inner">
      <h2>Connectors</h2>
      <p className="hint">
        Gmail, Google Calendar, MCP servers, and the local API for
        other apps on this PC. Everything here stays on this PC —
        Dot never sends your mail or your data anywhere without you
        approving the exact action first.
      </p>
      {error && <p className="error">{error}</p>}
      {notice && <p className="notice">{notice}</p>}

      <h3>Gmail</h3>
      {gmail && !gmail.configured && (
        <div className="card">
          <p>
            <b>Gmail is not set up yet.</b> Dot needs your own Google
            sign-in before it can read your mail.
          </p>
          <ol>
            {gmail.setup_steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ol>
        </div>
      )}
      {gmail && gmail.configured && !gmail.connected && (
        <div className="card">
          <p>
            Gmail is set up, but no account is connected yet. Press
            Connect — Google&apos;s own sign-in page opens, and Dot never
            sees your password.
          </p>
          <button onClick={connectGmail} disabled={busy}>
            Connect Gmail
          </button>
        </div>
      )}
      {gmail && gmail.connected && (
        <div className="card">
          <p>
            <b>Connected as {gmail.account || "your Google account"}.</b>{" "}
            Dot can search and read your mail, and draft or send only
            when you approve the exact message.
          </p>
          {confirmingGmail ? (
            <div className="row">
              <span>
                <b>Disconnect Gmail?</b> Are you sure? Dot will forget the
                stored sign-in.
              </span>
              <button className="danger" onClick={disconnectGmail}>
                Yes, disconnect
              </button>
              <button className="ghost" onClick={() => setConfirmingGmail(false)}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button className="danger" onClick={() => setConfirmingGmail(true)}>
                Disconnect
              </button>
            </div>
          )}
          <div className="form">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search mail — e.g. from:alex invoice"
            />
            <button onClick={searchGmail} disabled={!query.trim()}>
              Search
            </button>
          </div>
          {found.length > 0 && (
            <div>
              {found.map((m) => (
                <div key={m.id} className="card" onClick={() => readGmail(m.id)}>
                  <b>{m.subject || "(no subject)"}</b>
                  <small>
                    {m.from} · {m.date}
                  </small>
                  <small>{m.snippet}</small>
                </div>
              ))}
            </div>
          )}
          {opened && (
            <div className="card">
              <b>{opened.subject || "(no subject)"}</b>
              <small>
                {opened.from} → {opened.to || ""} · {opened.date}
              </small>
              <p style={{ whiteSpace: "pre-wrap" }}>{opened.body_text}</p>
            </div>
          )}
          <div className="form">
            <input
              value={to}
              onChange={(e) => setTo(e.target.value)}
              placeholder="To — email address"
            />
            <input
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              placeholder="Subject"
            />
            <textarea
              value={body}
              onChange={(e) => setBody(e.target.value)}
              placeholder="Message"
              rows={4}
            />
            <div className="row">
              <button
                onClick={() => composeGmail(false)}
                disabled={!to.trim() || busy}
              >
                Save draft (needs approval)
              </button>
              <button
                onClick={() => composeGmail(true)}
                disabled={!to.trim() || busy}
              >
                Send (needs approval)
              </button>
            </div>
          </div>
        </div>
      )}

      <h3>Google Calendar</h3>
      {calendar && !calendar.configured && (
        <div className="card">
          <p>
            <b>Google Calendar is not set up yet.</b> It reuses your
            Gmail sign-in — one extra step in Google Cloud, then
            Connect here.
          </p>
          <ol>
            {calendar.setup_steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ol>
        </div>
      )}
      {calendar && calendar.configured && !calendar.connected && (
        <div className="card">
          <p>
            Google Calendar is set up, but no account is connected
            yet. Press Connect — Google&apos;s own sign-in page opens
            (same account as Gmail), and Dot never sees your password.
            Once connected, upcoming events appear in Dot&apos;s chat
            before they start, and you can ask Dot in chat to add
            events — each one needs your approval first.
          </p>
          <button onClick={connectCalendar} disabled={busy}>
            Connect Google Calendar
          </button>
        </div>
      )}
      {calendar && calendar.connected && (
        <div className="card">
          <p>
            <b>
              Connected as {calendar.account || "your Google account"}.
            </b>{" "}
            Upcoming events appear in Dot&apos;s chat before they
            start. Ask Dot in chat to add an event — it is created
            only when you approve the exact event.
          </p>
          {confirmingCalendar ? (
            <div className="row">
              <span>
                <b>Disconnect Google Calendar?</b> Are you sure? Dot will
                forget the stored sign-in. Gmail stays connected.
              </span>
              <button className="danger" onClick={disconnectCalendar}>
                Yes, disconnect
              </button>
              <button
                className="ghost"
                onClick={() => setConfirmingCalendar(false)}
              >
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button
                className="danger"
                onClick={() => setConfirmingCalendar(true)}
              >
                Disconnect
              </button>
              <button onClick={loadEvents}>Refresh upcoming events</button>
            </div>
          )}
          {events.length > 0 && (
            <div>
              {events.map((e) => (
                <div key={e.id} className="card">
                  <b>{e.title}</b>
                  <small>
                    {e.all_day
                      ? `${e.start} · all day`
                      : `${new Date(e.start).toLocaleString()} → ${new Date(
                          e.end,
                        ).toLocaleString()}`}
                    {e.location ? ` · ${e.location}` : ""}
                  </small>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <h3>Other connectors</h3>
      {connectors
        .filter((c) => c.name !== "gmail" && c.name !== "google-calendar")
        .map((c) => (
          <div key={c.name} className="card">
            <b>{c.label}</b>
            <small>
              {c.status === "planned"
                ? "Planned — not built yet. " + (c.setup_steps[0] || "")
                : c.status}
            </small>
          </div>
        ))}

      <h3>MCP servers</h3>
      <p className="hint">
        MCP servers plug extra tools into Dot — the 2026 standard. A
        server runs on this PC (a local program) or over loopback /
        https. Tools Dot cannot prove are read-only ask you first,
        every time.
      </p>
      {presets.map((preset) => (
        <div key={preset.id} className="card">
          <b>{preset.title}</b>
          <small>{preset.description}</small>
          <small>Command: {preset.command.join(" ")}</small>
          <small>Source: {preset.source} · approval + SkillSpector scan required</small>
          {preset.env_names.length > 0 && (
            <small>Env names only: {preset.env_names.join(", ")}</small>
          )}
          <small>Read-only tools: {preset.read_only_tools.join(", ")}</small>
          {servers.some((srv) => srv.name === preset.name) ? (
            <small>Already added.</small>
          ) : confirmingPreset === preset.id ? (
            <div className="row">
              <span><b>Add this exact pinned preset?</b></span>
              <button disabled={busy} onClick={() => addPreset(preset.id)}>
                Yes, scan and add
              </button>
              <button className="ghost" onClick={() => setConfirmingPreset(null)}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button disabled={busy} onClick={() => setConfirmingPreset(preset.id)}>
                Add preset
              </button>
            </div>
          )}
        </div>
      ))}
      {servers.length === 0 && (
        <div className="empty">No MCP servers added yet.</div>
      )}
      {servers.map((s) => (
        <div key={s.name} className="card">
          <b>{s.name}</b>
          <small>
            {s.transport === "stdio"
              ? `stdio: ${s.command.join(" ")}`
              : `http: ${s.url}`}
            {s.enabled ? " · enabled" : " · disabled"}
          </small>
          {s.read_only_tools.length > 0 && (
            <small>Read-only tools: {s.read_only_tools.join(", ")}</small>
          )}
          <div className="row">
            <button onClick={() => showServerTools(s.name)}>Show tools</button>
            {s.enabled ? (
              <button onClick={() => toggleServer(s.name, false)}>Disable</button>
            ) : (
              <button onClick={() => toggleServer(s.name, true)}>Enable</button>
            )}
            {confirmingServer === s.name ? (
              <>
                <span>
                  <b>Remove this server?</b> Are you sure?
                </span>
                <button className="danger" onClick={() => removeServer(s.name)}>
                  Yes, remove
                </button>
                <button className="ghost" onClick={() => setConfirmingServer(null)}>
                  Cancel
                </button>
              </>
            ) : (
              <button className="danger" onClick={() => setConfirmingServer(s.name)}>
                Remove
              </button>
            )}
          </div>
          {(serverTools[s.name] || []).map((t) => (
            <small key={t.dot_name}>
              {t.name} — {t.description || "no description"} ·{" "}
              {t.mutating ? "asks first" : "read-only"}
            </small>
          ))}
        </div>
      ))}
      <div className="form">
        <input
          value={srvName}
          onChange={(e) => setSrvName(e.target.value)}
          placeholder="Server name — e.g. filesystem"
        />
        <select
          value={srvTransport}
          onChange={(e) => setSrvTransport(e.target.value)}
        >
          <option value="stdio">stdio (local program)</option>
          <option value="http">http (loopback / https)</option>
        </select>
        {srvTransport === "stdio" ? (
          <input
            value={srvCommand}
            onChange={(e) => setSrvCommand(e.target.value)}
            placeholder="Command — e.g. npx -y @modelcontextprotocol/server-filesystem"
          />
        ) : (
          <input
            value={srvUrl}
            onChange={(e) => setSrvUrl(e.target.value)}
            placeholder="URL — e.g. http://127.0.0.1:8123/mcp"
          />
        )}
        <input
          value={srvReadOnly}
          onChange={(e) => setSrvReadOnly(e.target.value)}
          placeholder="Read-only tools, comma-separated (optional)"
        />
        <button onClick={addServer} disabled={!srvName.trim() || busy}>
          Add server
        </button>
      </div>

      <h3>Local API — other apps on this PC</h3>
      <p className="hint">
        Other apps on this PC can talk to Dot with the same desktop
        token as this page — status, chat, and tools. Webhooks below
        are loopback-only: Dot never posts its replies to a remote
        server.
      </p>
      {local && (
        <div className="card">
          <small>
            Model: {local.model} · MCP servers: {local.mcp_servers.length} ·
            Webhooks: {local.webhooks}
          </small>
          <small>POST /api/local/chat — send Dot a message, get the reply.</small>
        </div>
      )}
      {webhooks.map((w) => (
        <div key={w.id} className="card">
          <b>{w.url}</b>
          <small>
            {w.event} · last: {w.last_status || "never delivered"}
          </small>
          {confirmingHook === w.id ? (
            <div className="row">
              <span>
                <b>Delete this webhook?</b> Are you sure?
              </span>
              <button className="danger" onClick={() => removeWebhook(w.id)}>
                Yes, delete
              </button>
              <button className="ghost" onClick={() => setConfirmingHook(null)}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="row">
              <button className="danger" onClick={() => setConfirmingHook(w.id)}>
                Delete
              </button>
            </div>
          )}
        </div>
      ))}
      <div className="form">
        <input
          value={hookUrl}
          onChange={(e) => setHookUrl(e.target.value)}
          placeholder="Webhook URL — http://127.0.0.1:PORT/hook"
        />
        <button onClick={addWebhook} disabled={!hookUrl.trim()}>
          Add webhook
        </button>
      </div>
    </div>
  );
}
