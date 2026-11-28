import { useCallback, useEffect, useState } from "react";
import {
  api,
  type PermissionList,
  type SitePermission,
  type ToolPermission,
} from "../api/client";

/** Permissions — LIVE. Per-tool and per-site rules (v2 items 5.9,
 * 13.4), set by the user only — never by the model, never by a web
 * page or a file (no tool writes them).
 *
 * - Tool rules: "deny" refuses that tool outright for Dot's own
 *   actions. No rule means "ask" — the existing behaviour (reads run
 *   at once, changes ask on a card).
 * - Site rules: one browser tool on one site (the page's host).
 *   "deny" refuses that tool on that site. "allow" only means "no
 *   extra block" — it NEVER bypasses the approval gate for a change.
 *   A site can never grant itself a new power.
 *
 * The model-integrity pin lives here too (v2 item 9.10): pin the
 * digest Ollama reports for the model you trust; Dot checks it again
 * before every load and refuses to load a model whose files changed.
 */
const BROWSER_TOOLS = [
  "browser_open",
  "browser_read",
  "browser_click",
  "browser_fill",
  "browser_download",
  "browser_close",
];

const MODES = ["allow", "ask", "deny"] as const;

// Every tool a rule can cover (mirrors skills.KNOWN_TOOLS) — the form
// below lets the user create a tool rule; without it the list could
// only ever change rules that already existed.
const TOOLS = [
  "read_file", "write_file", "list_dir",
  "remember", "search_documents", "save_document",
  "search_notes", "save_note",
  "browser_open", "browser_read", "browser_click", "browser_fill",
  "browser_download", "browser_close",
  "shell", "delete_file",
  "gui_move", "gui_click", "gui_double_click", "gui_scroll",
  "gui_type", "gui_key",
  "schedule_task",
  "media_banner", "media_image_resize", "media_video_trim",
  "media_audio_trim",
];

const AUTONOMY_DESCRIPTIONS: Record<string, string> = {
  ask: "Every change opens an approval card first. Deletes need two confirmations.",
  "auto-review":
    "Reversible writes (files, documents, notes, media) run at once and are listed in Approvals for review + Undo. Shell, browser, GUI, deletes, and credentials still ask.",
  "run-everything":
    "Everything runs at once — except deletes (always two confirmations), credential fills (always a card), and money (Dot has no money tool). Deny rules still win.",
};

export default function PermissionsPane() {
  const [perms, setPerms] = useState<PermissionList | null>(null);
  const [autonomy, setAutonomy] = useState<{
    mode: string;
    label: string;
    modes: { value: string; label: string }[];
  } | null>(null);
  const [site, setSite] = useState("");
  const [tool, setTool] = useState("shell");
  const [toolMode, setToolMode] = useState("deny");
  const [siteTool, setSiteTool] = useState(BROWSER_TOOLS[2]);
  const [siteMode, setSiteMode] = useState<string>("deny");
  const [modelName, setModelName] = useState("qwen3:8b");
  const [integrity, setIntegrity] = useState<{
    ok: boolean;
    verified: boolean;
    reason: string;
    expected: string | null;
    actual: string | null;
  } | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => {
    api.permissions
      .list()
      .then(setPerms)
      .catch((e) => setError(String(e)));
    api.autonomy
      .get()
      .then(setAutonomy)
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => refresh(), [refresh]);

  async function setMode(mode: string) {
    setError("");
    setNote("");
    try {
      const r = await api.autonomy.set(mode);
      if (!r.ok) setError(r.error || "Could not change the mode.");
      else {
        setNote(`Autonomy mode is now ${r.label}.`);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function setToolRule(tool: string, mode: string) {
    setError("");
    setNote("");
    try {
      const r = await api.permissions.setTool(tool, mode);
      if (!r.ok) setError(r.error || "Could not save the rule.");
      else {
        setNote(`Tool ${tool} is now ${mode}.`);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function addToolRule() {
    if (busy) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      const r = await api.permissions.setTool(tool, toolMode);
      if (!r.ok) setError(r.error || "Could not save the rule.");
      else {
        setNote(`Tool ${tool} is now ${toolMode}.`);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function addSiteRule() {
    const host = site.trim().toLowerCase();
    if (!host || busy) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      const r = await api.permissions.setSite(host, siteTool, siteMode);
      if (!r.ok) setError(r.error || "Could not save the rule.");
      else {
        setNote(`${siteTool} on ${host} is now ${siteMode}.`);
        setSite("");
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function removeSiteRule(rule: SitePermission) {
    setError("");
    setNote("");
    try {
      const r = await api.permissions.deleteSite(rule.site, rule.tool);
      if (!r.ok) setError(r.error || "Could not delete the rule.");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
  }

  async function checkIntegrity() {
    setError("");
    try {
      const r = await api.integrity.get(modelName.trim() || "qwen3:8b");
      setIntegrity(r);
    } catch (e) {
      setError(String(e));
    }
  }

  async function pinModel() {
    setError("");
    setNote("");
    try {
      const r = await api.integrity.pin(modelName.trim() || "qwen3:8b");
      if (!r.ok) setError(r.error || "Could not pin the model.");
      else {
        setNote(`Pinned ${r.model} — digest ${r.digest}.`);
        checkIntegrity();
      }
    } catch (e) {
      setError(String(e));
    }
  }

  async function unpinModel() {
    setError("");
    setNote("");
    try {
      const r = await api.integrity.unpin(modelName.trim() || "qwen3:8b");
      if (!r.ok) setError(r.error || "Could not remove the pin.");
      else {
        setNote(`Pin removed for ${modelName.trim() || "qwen3:8b"}.`);
        setIntegrity(null);
      }
    } catch (e) {
      setError(String(e));
    }
  }

  const tools: ToolPermission[] = perms?.tools ?? [];
  const sites: SitePermission[] = perms?.sites ?? [];

  return (
    <div className="section-inner">
      <h2>Permissions</h2>
      <p className="hint">
        Who Dot may act for, tool by tool and site by site. These rules
        are yours only — no web page, file, or model instruction can
        change them. A site can never grant itself a new power: Deny
        refuses outright, Ask is the normal approval card, and Allow
        never skips the approval gate for a change.
      </p>
      {error && <p className="error">{error}</p>}
      {note && <p className="hint">{note}</p>}

      <h3>Autonomy mode</h3>
      <p className="hint">
        How much Dot may do without asking first. This is the mode the
        status-strip pill shows. Deny rules below always win, deletes
        always need two confirmations, and credential fills always ask.
      </p>
      {autonomy && (
        <div className="form">
          <select
            value={autonomy.mode}
            onChange={(e) => setMode(e.target.value)}
            aria-label="Autonomy mode"
          >
            {autonomy.modes.map((m) => (
              <option key={m.value} value={m.value}>
                {m.label}
              </option>
            ))}
          </select>
        </div>
      )}
      {autonomy && (
        <p className="hint">
          {AUTONOMY_DESCRIPTIONS[autonomy.mode] ?? ""}
        </p>
      )}

      <h3>Tool rules</h3>
      <div className="form">
        <select
          value={tool}
          onChange={(e) => setTool(e.target.value)}
          aria-label="Tool"
        >
          {TOOLS.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <select
          value={toolMode}
          onChange={(e) => setToolMode(e.target.value)}
          aria-label="Tool mode"
        >
          {MODES.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <button type="button" className="btn primary" onClick={addToolRule}>
          Add tool rule
        </button>
      </div>
      {tools.length === 0 ? (
        <p className="hint">
          No tool rules yet — every tool behaves as before (reads run
          at once, changes ask on a card). Set a tool to Deny to refuse
          it outright.
        </p>
      ) : (
        <ul>
          {tools.map((t) => (
            <li key={t.tool}>
              <b>{t.tool}</b> —{" "}
              <select
                value={t.mode}
                onChange={(e) => setToolRule(t.tool, e.target.value)}
                aria-label={`Permission for ${t.tool}`}
              >
                {MODES.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </li>
          ))}
        </ul>
      )}

      <h3>Site rules (browser tools)</h3>
      <div className="form">
        <input
          value={site}
          onChange={(e) => setSite(e.target.value)}
          placeholder="Site — e.g. github.com"
        />
        <select
          value={siteTool}
          onChange={(e) => setSiteTool(e.target.value)}
          aria-label="Browser tool"
        >
          {BROWSER_TOOLS.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <select
          value={siteMode}
          onChange={(e) => setSiteMode(e.target.value)}
          aria-label="Mode"
        >
          {MODES.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <button type="button" className="btn primary" onClick={addSiteRule}>
          Add rule
        </button>
      </div>
      {sites.length === 0 ? (
        <p className="hint">
          No site rules yet — every site behaves as before.
        </p>
      ) : (
        <ul>
          {sites.map((s) => (
            <li key={`${s.site}:${s.tool}`}>
              <b>{s.site}</b> — {s.tool} — <b>{s.mode}</b>{" "}
              <button
                type="button"
                className="btn"
                onClick={() => removeSiteRule(s)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}

      <h3>Model integrity</h3>
      <p className="hint">
        Pin the model file you trust. Dot checks its digest before
        every load — a model whose files changed refuses to load. No
        pin means no check, and the model loads as before.
      </p>
      <div className="form">
        <input
          value={modelName}
          onChange={(e) => setModelName(e.target.value)}
          placeholder="Model — e.g. qwen3:8b"
        />
        <button type="button" className="btn" onClick={checkIntegrity}>
          Check
        </button>
        <button type="button" className="btn primary" onClick={pinModel}>
          Pin this model
        </button>
        <button type="button" className="btn" onClick={unpinModel}>
          Remove pin
        </button>
      </div>
      {integrity && (
        <p className="hint">
          {integrity.ok
            ? integrity.verified
              ? `Verified — digest matches the pin.`
              : `Not pinned — ${integrity.reason}`
            : `Refused — ${integrity.reason}`}
        </p>
      )}
    </div>
  );
}
