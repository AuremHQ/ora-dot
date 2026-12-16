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
