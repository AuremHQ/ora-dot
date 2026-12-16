import { useCallback, useEffect, useRef, useState } from "react";
import { api, type PluginEntry, type PluginRefusal } from "../api/client";
import CardShell from "./CardShell";

/** Plugins as a chat card: what is installed, its SkillSpector score,
 * what was refused and why, and Turn on / Turn off. Installing and
 * removing stay in the full Skills page, behind the scan. Names and
 * reasons are shown as text, never HTML. A second click while one
 * change is running does nothing. */
export default function PluginsCard() {
  const [plugins, setPlugins] = useState<PluginEntry[]>([]);
  const [refused, setRefused] = useState<PluginRefusal[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const busyRef = useRef(false);

  const load = useCallback(() => {
    api.plugins
      .list()
      .then((d) => {
        setPlugins(d.plugins);
        setRefused(d.refused);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  async function toggle(p: PluginEntry) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(p.name);
    setNote("");
    try {
      const r = p.enabled ? await api.plugins.disable(p.name) : await api.plugins.enable(p.name);
      if (!r.ok) setNote("Could not change that. Try again.");
    } catch {
      setNote("Could not change that. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(null);
      load();
    }
  }

  const empty = state === "ready" && plugins.length === 0 && refused.length === 0;
  return (
    <CardShell
      title="Plugins"
      line="Your plugins. Turn one on or off. A new plugin is scanned by SkillSpector first, and a blocked one is never installed."
      source="Plugins (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load plugins."
      emptyText="No plugins installed yet."
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
      {plugins.length > 0 && (
        <ul>
          {plugins.map((p) => (
            <li key={p.name}>
              <strong>{p.name}</strong>{" "}
              <span className="tag">{p.enabled ? "on" : "off"}</span>
              <div className="note">
                {p.score === null ? "Not scanned" : `Score ${p.score}`}
                {p.severity ? ` · ${p.severity}` : ""}
              </div>
              <div className="actions" style={{ marginTop: 4 }}>
                <button
                  type="button"
                  className="btn"
                  disabled={busy !== null}
                  onClick={() => void toggle(p)}
                >
                  {p.enabled ? "Turn off" : "Turn on"}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {refused.length > 0 && (
        <>
          <p className="note">Refused by the scan (not installed):</p>
          <ul>
            {refused.map((r) => (
              <li key={`${r.name}-${r.at}`}>
                <strong>{r.name}</strong> <span className="tag">blocked</span>
                <div className="note">{r.reason}</div>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="note">
        To add a plugin, use the Skills page. Every new plugin is scanned by SkillSpector first.
      </p>
    </CardShell>
  );
}
