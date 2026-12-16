import CardShell from "./CardShell";

/** Dot speaks first (chunk 7): finished work arrives in the chat
 * as this card, in the same thread, and survives a reload. Text
 * only — the title/body are rendered as words, never markup.
 * Existing classes only; colours and design are untouched. */
export default function ProactiveCard({
  state,
}: {
  state: { kind?: string; title?: string; body?: string };
}) {
  const title = state.title?.trim() || "Dot";
  return (
    <CardShell
      title={title}
      line="Dot finished this and told you here."
      source="Dot (this PC)"
      state="ready"
      errorText=""
      emptyText=""
      onRetry={() => undefined}
    >
      {state.body?.trim() && <p className="note">{state.body}</p>}
      {state.kind && (
        <p className="note">
          <span className="tag">{state.kind}</span>
        </p>
      )}
    </CardShell>
  );
}
