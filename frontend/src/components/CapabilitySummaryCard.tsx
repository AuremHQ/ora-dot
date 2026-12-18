import { useCallback, useEffect, useState } from "react";

/** Capability summary card (Self-Ability F5, D9): "what can you
 * do" — enabled forged skills, a new badge (P19) and a wrong-flag
 * button. Existing classes only, colours untouched. */
interface CapabilitySkill {
  name: string;
  version: string;
  description: string;
  darja: number;
  is_new: boolean;
  use_count: number;
  fail_count: number;
}

export default function CapabilitySummaryCard() {
  const [skills, setSkills] = useState<CapabilitySkill[]>([]);
  const [disabled, setDisabled] = useState(0);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const refresh = useCallback(() => {
    fetch("/api/forge/capability-summary")
      .then((r) => r.json())
      .then((d) => {
        setSkills(d.card?.skills ?? []);
        setDisabled(d.card?.disabled_count ?? 0);
        setLoaded(true);
      })
      .catch(() => {
        setError("The capability list could not be loaded.");
        setLoaded(true);
      });
  }, []);

  useEffect(refresh, [refresh]);

  const flagWrong = (name: string) => {
    fetch(`/api/forge/skills/${name}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ok: false, text: "galat" }),
    })
      .then(() => refresh())
      .catch(() => setError(`Could not flag ${name}.`));
  };

  return (
    <article className="approval" aria-label="Capability summary">
      <h4>What I can do</h4>
      <p className="note">
        I built these skills myself. If one looks wrong, flag it —
        if it keeps being wrong, a report to disable it will follow.
      </p>
      {error && <p className="note">{error}</p>}
      {loaded && skills.length === 0 && (
        <p className="note">No forged skills yet.</p>
      )}
      {skills.map((s) => (
        <div className="card" key={s.name}>
          <div className="row">
            <strong>{s.name}</strong>
            <span className="skill-tag">v{s.version}</span>
            <span className="skill-tag">Tier {s.darja}</span>
            {s.is_new && <span className="skill-tag">new</span>}
          </div>
          <p className="hint">{s.description}</p>
          <p className="hint">
            Used {s.use_count} · failed {s.fail_count}
          </p>
          <div className="row">
            <button
              type="button"
              className="ghost"
              onClick={() => flagWrong(s.name)}
            >
              This is wrong
            </button>
          </div>
        </div>
      ))}
      {disabled > 0 && (
        <p className="note">{disabled} skill(s) disabled.</p>
      )}
    </article>
  );
}
