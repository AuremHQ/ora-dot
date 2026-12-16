import { useCallback, useEffect, useState } from "react";

/** Forged-skill code-diff approval card (Self-Ability F4, P2/P9).
 * Darja 2/3 skill: description + asal code diff + scan + test + lint.
 * Diff ke bina Approve button band rehta hai — description-only
 * approve kabhi nahi. Existing classes only, colours untouched. */
export interface ForgedSkillCard {
  name: string;
  version: string;
  description: string;
  darja: number;
  requires_teji_go: boolean;
  diff: string;
  scan_report: { status: string; output: string };
  test_output: { status: string; output: string };
  lint_output: { status: string; output: string };
  can_approve: boolean;
  blockers: string[];
}

export default function ForgedSkillApprovalCard({
  card,
  onApprove,
  onDeny,
}: {
  card: ForgedSkillCard;
  onApprove: () => void;
  onDeny: () => void;
}) {
  return (
    <article className="approval" aria-label="Forged skill approval">
      <div className="approval-head">
        <h4 className="approval-action">
          Nayi skill: {card.name} v{card.version}
        </h4>
        <span className="tag">Darja {card.darja}</span>
        {card.requires_teji_go && (
          <span className="tag undo-tag">Teji GO zaroori</span>
        )}
      </div>
      <p className="note">{card.description}</p>
      <p className="note">
        Scan {card.scan_report.status} · test {card.test_output.status} ·
        lint {card.lint_output.status}
      </p>
      {card.diff ? (
        <details className="approval-details" open>
          <summary>Code diff</summary>
          <pre className="diff-view" aria-label={`Code diff for ${card.name}`}>
            {card.diff}
          </pre>
        </details>
      ) : (
        <p className="note">Code diff nahi hai — approve nahi ho sakta.</p>
      )}
      {card.blockers.length > 0 && (
        <p className="note">{card.blockers.join(" · ")}</p>
      )}
      <div className="actions">
        <button
          type="button"
          className="btn"
          disabled={!card.can_approve}
          onClick={onApprove}
        >
          Approve
        </button>
        <button type="button" className="btn" onClick={onDeny}>
          Nahi
        </button>
      </div>
    </article>
  );
}


/** Pending Darja 2 cards section (wiring): backend pending queue se
 * cards laakar screen par dikhati hai. Approve = Teji GO (P9),
 * Nahi = deny, card hat jati hai, register kuch nahi hota.
 * Existing classes only, colours untouched. */
export function ForgedSkillApprovalCards() {
  const [items, setItems] = useState<
    { id: string; card: ForgedSkillCard }[]
  >([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const refresh = useCallback(() => {
    fetch("/api/forge/darja2/pending")
      .then((r) => r.json())
      .then((d) => {
        setItems(d.cards ?? []);
        setLoaded(true);
      })
      .catch(() => {
        setError("Pending approval cards load nahi hue.");
        setLoaded(true);
      });
  }, []);

  useEffect(refresh, [refresh]);

  const act = (id: string, action: "approve" | "deny") => {
    fetch(`/api/forge/darja2/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(
        action === "approve" ? { id, approver: "teji" } : { id },
      ),
    })
      .then(async (r) => {
        if (!r.ok) {
          const d = await r.json().catch(() => ({}));
          setError(d.error ?? `${action} nahi hua.`);
        }
        refresh();
      })
      .catch(() => setError(`${action} nahi hua.`));
  };

  return (
    <div className="pane">
      <h2>Skill approval pending</h2>
      <p className="hint">
        Darja 2/3 skill yahan rukti hai — code diff dekh kar hi
        Approve karo, bina diff approve nahi hoga.
      </p>
      {error && <p className="error">{error}</p>}
      {loaded && items.length === 0 && (
        <p className="hint">Koi Darja 2 skill approval pending nahi hai.</p>
      )}
      {items.map((item) => (
        <ForgedSkillApprovalCard
          key={item.id}
          card={item.card}
          onApprove={() => act(item.id, "approve")}
          onDeny={() => act(item.id, "deny")}
        />
      ))}
    </div>
  );
}
