/** Empty states (presentation guide spec 9b) — the four kinds must
 * look different, and a failed load must never look like a true
 * empty. One component, four kinds:
 *
 * - ``first-use`` — the pane has never had anything: a template line
 *   plus ONE call to action (the form above is the action, the
 *   button focuses it).
 * - ``cleared`` — the user cleared the last item: neutral, no
 *   fanfare, one create action.
 * - ``no-results`` — a search found nothing: names the query and
 *   offers Clear search.
 * - ``error`` — the list failed to load: amber, says so plainly,
 *   and offers Retry. Never a bare nothing-found line, never shown
 *   while loading — callers render this only after the load settles.
 *
 * Callers own the loading state: while loading they show
 * "Loading…" and no EmptyState at all. */
export type EmptyKind = "first-use" | "cleared" | "no-results" | "error";

export default function EmptyState({
  kind,
  title,
  body,
  query,
  actionLabel,
  onAction,
  onRetry,
}: {
  kind: EmptyKind;
  title: string;
  body: string;
  /** The search text, for no-results — shown so the user sees what
   * was searched for. */
  query?: string;
  /** The one call to action (first-use / cleared). */
  actionLabel?: string;
  onAction?: () => void;
  /** Error kind only: re-run the load. */
  onRetry?: () => void;
}) {
  return (
    <div className={`empty-state kind-${kind}`} data-kind={kind} role="status">
      <b>{title}</b>
      {kind === "no-results" && query !== undefined && (
        <p>
          No results for &ldquo;{query}&rdquo;. Try different words, or
          clear the search.
        </p>
      )}
      <p>{body}</p>
      {kind === "error" && onRetry && (
        <div className="row">
          <button type="button" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}
      {kind !== "error" && actionLabel && onAction && (
        <div className="row">
          <button type="button" onClick={onAction}>
            {actionLabel}
          </button>
        </div>
      )}
    </div>
  );
}
