import { Component, type ReactNode } from "react";

/**
 * Part E spec 21: the crash boundary. A render error anywhere in
 * the chat area must never white-page Dot and never lose the
 * thread: the sidebar stays up (it lives OUTSIDE this boundary),
 * the chats are safe in the database, and the user gets Reload +
 * Copy error. The boundary only wraps the main chat column — a
 * crash in the sidebar itself is out of scope for this net.
 */
export default class ErrorBoundary extends Component<
  { children: ReactNode },
  { error: Error | null }
> {
  constructor(props: { children: ReactNode }) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: { componentStack: string }) {
    // The console is the log here — the error never leaves the
    // machine, and the thread is safe in the database either way.
    console.error("Dot's screen hit a snag:", error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const text = `${error.name}: ${error.message}\n${error.stack ?? ""}`;
    return (
      <div className="error-boundary" role="alert">
        <b>Dot&apos;s screen hit a snag. Your chats are safe.</b>
        <p>
          Something on this screen broke. Your chats are saved — reload
          to try again, or copy the error to share it.
        </p>
        <div className="failure-actions">
          <button
            type="button"
            className="btn primary"
            onClick={() => window.location.reload()}
          >
            Reload
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => {
              const done = (ok: boolean) => {
                if (!ok) {
                  window.prompt("Copy this error:", text);
                }
              };
              if (navigator.clipboard?.writeText) {
                navigator.clipboard.writeText(text).then(
                  () => done(true),
                  () => done(false),
                );
              } else {
                done(false);
              }
            }}
          >
            Copy error
          </button>
        </div>
        <details className="failure-details">
          <summary>Details</summary>
          <pre>{text}</pre>
        </details>
      </div>
    );
  }
}
