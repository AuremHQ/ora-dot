import { useCallback, useEffect, useState } from "react";
import {
  api,
  type BuiltinPlugin,
  type PluginEntry,
  type PluginRefusal,
} from "../api/client";
import EmptyState from "./EmptyState";

/** Skills & Plugins — LIVE (Phase 2, wired to /api/plugins/*).
 *
 * Teji's hard rule, built in, not weakened: every install runs a
 * SkillSpector scan FIRST and a critical/high finding BLOCKS it —
 * nothing is copied, the refusal (score + findings) is recorded and
 * shown here. A missing scanner, a failed scan, or an unreadable
 * report blocks the install too. Installing always needs the user's
 * explicit approval: the install card shows what the skill is and
 * asks first; only Approve sends approved=true. Uninstall needs two
 * confirmations, like every live delete. */

function ScoreBadge({ score, severity }: { score: number | null; severity: string | null }) {
  if (score === null || score === undefined) {
    return <span className="badge proposed">Not scanned yet</span>;
  }
  const blocked = severity === "HIGH" || severity === "CRITICAL";
  return (
    <span className={blocked ? "badge failed" : "badge ok"}>
      SkillSpector {score} · {severity || "?"}
    </span>
  );
}

export default function SkillsPane() {
  const [plugins, setPlugins] = useState<PluginEntry[]>([]);
  const [refused, setRefused] = useState<PluginRefusal[]>([]);
  const [builtin, setBuiltin] = useState<BuiltinPlugin[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // Empty-state kinds (spec 9b): a failed list load gets the error
  // kind with Retry — it must not look like "no skills installed".
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);
  const [installPath, setInstallPath] = useState("");
  // The install the user is being asked to approve (path + label).
  const [pendingInstall, setPendingInstall] = useState<{ path: string; label: string } | null>(null);
  const [installResult, setInstallResult] = useState("");
  // The plugin the user confirmed once for uninstall ("are you sure?" step).
  const [pendingUninstall, setPendingUninstall] = useState<string | null>(null);
  const [busy, setBusy] = useState("");

  const refresh = useCallback(() => {
    setLoading(true);
    Promise.all([api.plugins.list(), api.plugins.builtin()])
      .then(([listed, built]) => {
        setPlugins(listed.plugins);
        setRefused(listed.refused);
        setBuiltin(built.builtin);
        if (listed.plugins.length > 0) setHadItems(true);
        setError("");
        setLoadError("");
      })
      .catch((e) => {
        setError(String(e));
        setLoadError(String(e));
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => refresh(), [refresh]);

  async function doInstall(path: string) {
    setInstallResult("");
    setBusy("install");
    try {
      const r = await api.plugins.install(path, true);
      if (r.ok) {
        setInstallResult(
          `Installed ${r.plugin?.name}. SkillSpector score ${r.score ?? "?"} (${r.severity ?? "?"}).`,
        );
        setPendingInstall(null);
        setInstallPath("");
        refresh();
      } else if (r.blocked) {
        setInstallResult(
          `BLOCKED — install refused, nothing was copied. SkillSpector score ${r.score ?? "?"} (${r.severity ?? "?"}): ${r.reason ?? ""}`,
        );
        setPendingInstall(null);
        refresh();
      } else {
        setInstallResult(`Install failed: ${r.error ?? r.reason ?? "unknown error"}`);
        setPendingInstall(null);
      }
    } catch (e) {
      setInstallResult(`Install failed: ${String(e)}`);
      setPendingInstall(null);
    } finally {
      setBusy("");
    }
  }

  async function toggle(name: string, enable: boolean) {
    setBusy(name);
    try {
      const r = enable ? await api.plugins.enable(name) : await api.plugins.disable(name);
      if (!r.ok) setError(r.error || "toggle failed");
      else refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy("");
    }
  }

  async function uninstall(name: string) {
    setBusy(name);
    try {
      const r = await api.plugins.uninstall(name, true, true);
      if (!r.ok) setError(r.error || "uninstall failed");
      else {
        setPendingUninstall(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="section-inner">
      <h2>Skills &amp; Plugins</h2>
      <p className="hint">
        Built-in skills ship with Dot; extra skills come from a local
        folder — always with your approval first, and always scanned
        for safety before anything is installed.
      </p>
      {loading && <p className="hint">Loading…</p>}
      {error && !(loadError && plugins.length === 0) && (
        <p className="hint">
          <b>Something went wrong:</b> {error}
        </p>
      )}

      <div className="card">
        <b>Cinematic Skill — built-in</b>
        <span className="badge ok">LIVE</span>
        <small>
          Video trim/merge, auto-captions, Reels crop, banner templates,
          background removal, batch resize, audio cleanup. Ships with Dot.
        </small>
        {builtin.map((b) => (
          <div key={b.name} className="row">
            <small>{b.description}</small>
            <button
              disabled={busy !== "" || plugins.some((p) => p.name === b.name)}
              onClick={() => setPendingInstall({ path: b.path, label: b.name })}
            >
              {plugins.some((p) => p.name === b.name)
                ? "Installed"
                : "Install built-in pack"}
            </button>
          </div>
        ))}
      </div>

      <div className="card">
        <b>Install a skill from a local folder</b>
        <span className="badge ok">LIVE</span>
        <small>
          Paste the folder path (a GitHub repo works once you have checked
          it out locally — Dot never downloads a repo itself). Installing
          runs a SkillSpector scan first: a critical/high finding blocks
          the install and nothing is copied.
        </small>
        <div className="form row">
          <input
            id="skill-install-path"
            value={installPath}
            onChange={(e) => setInstallPath(e.target.value)}
            placeholder="Skill folder path, e.g. C:\Users\Teji\skills\my-skill"
            aria-label="Skill folder path"
          />
          <button
            disabled={busy !== "" || !installPath.trim()}
            onClick={() =>
              setPendingInstall({ path: installPath, label: installPath })
            }
          >
            Review install…
          </button>
        </div>
        {pendingInstall && (
          <div className="planned-note">
            <b>Install this skill?</b> {pendingInstall.label}
            <br />
            Dot will scan it with SkillSpector first. A critical/high
            finding blocks the install and nothing is copied. The skill
            can only act through the approval gate, like everything else.
            <div className="row">
              <button disabled={busy !== ""} onClick={() => doInstall(pendingInstall.path)}>
                {busy === "install" ? "Scanning & installing…" : "Approve install"}
              </button>
              <button className="ghost" onClick={() => setPendingInstall(null)}>
                Cancel
              </button>
            </div>
          </div>
        )}
        {installResult && <p className="hint">{installResult}</p>}
      </div>

      <h3>Installed skills</h3>
      {loadError && plugins.length === 0 && !loading && (
        <EmptyState
          kind="error"
          title="Couldn’t load installed skills."
          body={`The list failed to load (${loadError}). No skill was uninstalled — try again.`}
          onRetry={refresh}
        />
      )}
      {!loadError &&
        plugins.length === 0 &&
        !loading &&
        (hadItems ? (
          <EmptyState
            kind="cleared"
            title="No extra skills installed."
            body="The last extra skill was uninstalled. Built-in skills still ship with Dot."
            actionLabel="Install a skill"
            onAction={() => {
              document.getElementById("skill-install-path")?.focus();
            }}
          />
        ) : (
          <EmptyState
            kind="first-use"
            title="No extra skills installed yet."
            body="Built-in skills ship with Dot. Install an extra one from a local folder above — it is scanned first, and a critical or high finding blocks the install."
            actionLabel="Install your first skill"
            onAction={() => {
              document.getElementById("skill-install-path")?.focus();
            }}
          />
        ))}
      {plugins.map((p) => (
        <div key={p.name} className="card">
          <b>{p.name}</b>
          <ScoreBadge score={p.score} severity={p.severity} />
          <small>
            {p.enabled ? "Enabled" : "Disabled"} · installed {p.installed_at}
            <br />
            From: {p.source}
          </small>
          <div className="row">
            <label className="sys-switch" title={p.enabled ? "Disable" : "Enable"}>
              <input
                type="checkbox"
                checked={p.enabled}
                disabled={busy !== ""}
                onChange={() => toggle(p.name, !p.enabled)}
                aria-label={`${p.enabled ? "Disable" : "Enable"} ${p.name}`}
              />
              <span className="sys-switch-track" />
            </label>
            {busy === p.name && <small>Working…</small>}
            {pendingUninstall === p.name ? (
              <>
                <button
                  className="danger"
                  disabled={busy !== ""}
                  onClick={() => uninstall(p.name)}
                >
                  Really delete it?
                </button>
                <button className="ghost" onClick={() => setPendingUninstall(null)}>
                  Cancel
                </button>
              </>
            ) : (
              <button
                className="danger"
                disabled={busy !== ""}
                onClick={() => setPendingUninstall(p.name)}
              >
                Uninstall
              </button>
            )}
          </div>
        </div>
      ))}

      {refused.length > 0 && (
        <>
          <h3>Blocked installs — refused by the safety scan</h3>
          {refused.map((r) => (
            <div key={r.name} className="card">
              <b>{r.name}</b>
              <ScoreBadge score={r.score} severity={r.severity} />
              <small>
                {r.reason} · {r.at}
                <br />
                From: {r.source}
              </small>
              {r.findings.map((f, i) => (
                <small key={i}>
                  {f.severity} · {f.category} · {f.pattern} ({f.file}
                  {f.line ? `:${f.line}` : ""})
                </small>
              ))}
            </div>
          ))}
        </>
      )}
    </div>
  );
}
