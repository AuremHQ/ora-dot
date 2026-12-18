import type { AutonomyDigest as Digest } from "../api/client";

/** §6 daily digest surface — inside the Settings Autonomy card.
 *
 * Only the backend's real data: auto-ops count + short list (the
 * evidence label arrives inside the line), merges today, breaker
 * state, undo-window items. No fake data; if empty it says so.
 *
 * There is deliberately no Undo button: the backend has no
 * autonomy undo API endpoint yet (only the internal undo()
 * function), so undo_ref is shown, not a fake button.
 *
 * Colours/design untouched — existing card/target/hint classes only. */
const MAX_LINES = 5;

export default function AutonomyDigest({
  digest,
  error,
}: {
  digest: Digest | null;
  error: string;
}) {
  if (error) {
    return <p className="hint">Could not load the digest: {error}</p>;
  }
  if (!digest) {
    return <p className="hint">Loading the digest…</p>;
  }
  const lines = digest.lines.slice(0, MAX_LINES);
  const more = digest.lines.length - lines.length;
  const reverts = digest.breaker.reverts_24h;
  return (
    <div>
      <span className="target">
        Auto-ops today: {digest.auto_ops} · Merges today:{" "}
        {digest.merges_today}
      </span>
      {digest.auto_ops === 0 ? (
        <p className="hint">
          No auto-op yet — when Dot does something on its own, it
          will show here.
        </p>
      ) : (
        <ul>
          {lines.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
          {more > 0 && <li>+{more} more</li>}
        </ul>
      )}
      <span className="target">
        {reverts === 0
          ? "Breaker: OK (0 reverts in 24 hours)"
          : `Breaker: ${reverts} reverts in the last 24 hours — a lane may be paused`}
      </span>
      <span className="target">
        Undo window ({digest.undo_window.hours} hours)
      </span>
      {digest.undo_window.items.length === 0 ? (
        <p className="hint">Nothing in the undo window.</p>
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
