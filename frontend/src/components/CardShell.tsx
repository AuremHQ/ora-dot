import type { ReactNode } from "react";

/** One frame for the chat cards of chunk 3 (Memory, Documents,
 * Drop Inbox): a title, ONE line saying what it is, the body, and a
 * source footer. The three states every card needs live here too, so
 * they look the same everywhere: Loading, Error (plain words + Retry,
 * never the raw server text) and Empty. Existing classes only —
 * colours and design are untouched. */
export default function CardShell({
  title,
  line,
  source,
  state,
  errorText,
  emptyText,
  onRetry,
  children,
}: {
  title: string;
  line: string;
  /** Where the data comes from, shown as "Source: <source>". */
  source: string;
  state: "loading" | "error" | "empty" | "ready";
  errorText: string;
  emptyText: string;
  onRetry: () => void;
  children?: ReactNode;
}) {
  return (
    <article className="approval" aria-label={title}>
      <h4>{title}</h4>
      <p className="note">{line}</p>
      {state === "loading" && <p className="note">Loading…</p>}
      {state === "error" && (
        <div role="alert">
          <p className="note">{errorText}</p>
          <button type="button" className="btn" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}
      {state === "empty" && <p className="note">{emptyText}</p>}
      {(state === "ready" || state === "empty") && children}
      <p className="note" style={{ marginTop: 8 }}>
        <small>Source: {source}</small>
      </p>
    </article>
  );
}
