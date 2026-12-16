import { useCallback, useEffect, useState } from "react";

/** Capability summary card (Self-Ability F5, D9): "tu kya kar sakta
 * hai" — enabled forged skills, naya badge (P19) aur galat flag
 * button ke saath. Existing classes only, colours untouched. */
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
        setError("Capability list load nahi hui.");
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
      .catch(() => setError(`Flag nahi laga ${name} par.`));
  };

  return (
    <article className="approval" aria-label="Capability summary">
      <h4>Main kya kar sakta hun</h4>
      <p className="note">
        Ye skills maine khud banayi hain. Galat lage to flag karo — baar
        baar galat hui to band karne ki report aayegi.
      </p>
      {error && <p className="note">{error}</p>}
      {loaded && skills.length === 0 && (
        <p className="note">Abhi koi forged skill nahi hai.</p>
      )}
      {skills.map((s) => (
        <div className="card" key={s.name}>
          <div className="row">
            <strong>{s.name}</strong>
            <span className="skill-tag">v{s.version}</span>
            <span className="skill-tag">Darja {s.darja}</span>
            {s.is_new && <span className="skill-tag">naya</span>}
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
              Galat hai
            </button>
          </div>
        </div>
      ))}
      {disabled > 0 && (
        <p className="note">{disabled} skill band (disabled) hai.</p>
      )}
    </article>
  );
}
