import { useCallback, useEffect, useState } from "react";

/** Forged skills (Self-Ability F1) — skills Dot made for itself.
 * List with enable/disable + delete; colours/classes are the existing
 * pane ones, untouched. */
interface ForgedSkill {
  name: string;
  version: string;
  description: string;
  risk_class: string;
  enabled: boolean;
  use_count: number;
  fail_count: number;
  last_used_at: string | null;
  test_status: string;
  scan_status: string;
  probe_status: string;
  lint_status: string;
}

export default function ForgedSkillsPane() {
  const [skills, setSkills] = useState<ForgedSkill[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const refresh = useCallback(() => {
    fetch("/api/forge/skills")
      .then((r) => r.json())
      .then((d) => {
        setSkills(d.skills ?? []);
        setLoaded(true);
      })
      .catch(() => {
        setError("Could not load forged skills.");
        setLoaded(true);
      });
  }, []);

  useEffect(refresh, [refresh]);

  const act = (name: string, action: "enable" | "disable" | "delete") => {
    const init: RequestInit =
      action === "delete" ? { method: "DELETE" } : { method: "POST" };
    const url =
      action === "delete"
        ? `/api/forge/skills/${name}`
        : `/api/forge/skills/${name}/${action}`;
    fetch(url, init)
      .then(() => refresh())
      .catch(() => setError(`Could not ${action} ${name}.`));
  };

  return (
    <div className="pane">
      <h2>Forged skills</h2>
      <p className="hint">
        Skills Dot made for itself. Disable one to stop it being picked;
        delete removes it for good.
      </p>
      {error && <p className="error">{error}</p>}
      {loaded && skills.length === 0 && (
        <p className="hint">No forged skills yet.</p>
      )}
      {skills.map((s) => (
        <div className="card" key={s.name}>
          <div className="row">
            <strong>{s.name}</strong>
            <span className="skill-tag">v{s.version}</span>
            <span className="skill-tag">{s.risk_class} risk</span>
            <span className="skill-tag">
              {s.enabled ? "enabled" : "disabled"}
            </span>
          </div>
          <p className="hint">{s.description}</p>
          <p className="hint">
            Used {s.use_count} · failed {s.fail_count}
            {s.last_used_at ? ` · last ${s.last_used_at}` : ""} · test{" "}
            {s.test_status} · scan {s.scan_status} · probe{" "}
            {s.probe_status} · lint {s.lint_status}
          </p>
          <div className="row">
            {s.enabled ? (
              <button
                type="button"
                className="ghost"
                onClick={() => act(s.name, "disable")}
              >
                Disable
              </button>
            ) : (
              <button
                type="button"
                className="ghost"
                onClick={() => act(s.name, "enable")}
              >
                Enable
              </button>
            )}
            <button
              type="button"
              className="danger"
              onClick={() => act(s.name, "delete")}
            >
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
