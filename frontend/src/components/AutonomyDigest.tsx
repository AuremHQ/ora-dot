import type { AutonomyDigest as Digest } from "../api/client";

/** §6 daily digest surface — Settings Autonomy card ke andar.
 *
 * Sirf backend ka asal data: auto-ops count + short list (evidence
 * label line ke andar hi aata hai), merges aaj, breaker state,
 * undo-window items. Koi fake data nahi; khali ho to saaf bolta hai.
 *
 * Undo button jaan-bujh kar nahi hai: backend me autonomy undo ka
 * API endpoint abhi nahi hai (sirf andar ka undo() function hai),
 * isliye undo_ref dikhta hai, jhootha button nahi.
 *
 * Colours/design untouched — existing card/target/hint classes hi. */
const MAX_LINES = 5;

export default function AutonomyDigest({
  digest,
  error,
}: {
  digest: Digest | null;
  error: string;
}) {
  if (error) {
    return <p className="hint">Digest nahi mila: {error}</p>;
  }
  if (!digest) {
    return <p className="hint">Digest load ho raha hai…</p>;
  }
  const lines = digest.lines.slice(0, MAX_LINES);
  const more = digest.lines.length - lines.length;
  const reverts = digest.breaker.reverts_24h;
  return (
    <div>
      <span className="target">
        Aaj ke auto-ops: {digest.auto_ops} · Merges aaj:{" "}
        {digest.merges_today}
      </span>
      {digest.auto_ops === 0 ? (
        <p className="hint">
          Abhi koi auto-op nahi hua — jab Dot khud kuch karega, yahan
          dikhega.
        </p>
      ) : (
        <ul>
          {lines.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
          {more > 0 && <li>+{more} aur</li>}
        </ul>
      )}
      <span className="target">
        {reverts === 0
          ? "Breaker: theek hai (24 ghante me 0 revert)"
          : `Breaker: ${reverts} revert pichle 24 ghante me — lane ruki ho sakti hai`}
      </span>
      <span className="target">
        Undo window ({digest.undo_window.hours} ghante)
      </span>
      {digest.undo_window.items.length === 0 ? (
        <p className="hint">Undo window me kuch nahi hai.</p>
      ) : (
        <ul>
          {digest.undo_window.items.map((item, i) => (
            <li key={i}>
              {item.name ?? "?"}
              {item.undo_ref ? ` — ${item.undo_ref}` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
