import { useCallback, useEffect, useState } from "react";

/** Forged-skill code-diff approval card (Self-Ability F4, P2/P9).
 * Tier 2/3 skill: description + the real code diff + scan + test
 * + lint. Without a diff the Approve button stays disabled — never
 * a description-only approve. Existing classes only, colours
 * untouched. */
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
          New skill: {card.name} v{card.version}
        </h4>
        <span className="tag">Tier {card.darja}</span>
        {card.requires_teji_go && (
          <span className="tag undo-tag">Teji's GO required</span>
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
        <p className="note">No code diff — this cannot be approved.</p>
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
          No
        </button>
      </div>
    </article>
  );
}


/** Pending Tier 2 cards section (wiring): brings cards from the
 * backend pending queue and shows them on screen. Approve = Teji's
 * GO (P9), No = deny, the card goes away, nothing is registered.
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
        setError("The pending approval cards could not be loaded.");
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
          setError(d.error ?? `${action} failed.`);
        }
        refresh();
      })
      .catch(() => setError(`${action} failed.`));
  };

  return (
    <div className="pane">
      <h2>Skill approval pending</h2>
      <p className="hint">
        Tier 2/3 skills wait here — approve only after reading the
        code diff; without a diff there is no approval.
      </p>
      {error && <p className="error">{error}</p>}
      {loaded && items.length === 0 && (
        <p className="hint">No Tier 2 skill approvals are pending.</p>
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
