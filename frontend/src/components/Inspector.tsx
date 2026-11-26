import { useState } from "react";
import type { AuditEvent } from "../api/client";
import ActivityPanel from "./ActivityPanel";
import CitedSourcesPane from "./CitedSourcesPane";

/** Right Inspector (280px, compact UI Nov 2026) — Activity / Sources
 * tabs. Activity is the audit log; Sources is the Cited Sources
 * pane (P2 target state, not built yet — the pane says so itself).
 * The inspector scrolls independently of the sidebar and the chat. */
export default function Inspector({
  audit,
  approvalsPending,
  onClose,
}: {
  audit: AuditEvent[];
  approvalsPending: number;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<"activity" | "sources">("activity");
  return (
    <aside className="inspector" aria-label="Inspector">
      <div className="inspector-tabs" role="tablist" aria-label="Inspector tabs">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "activity"}
          className={tab === "activity" ? "active" : ""}
          onClick={() => setTab("activity")}
        >
          Activity
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "sources"}
          className={tab === "sources" ? "active" : ""}
          onClick={() => setTab("sources")}
        >
          Sources
        </button>
        <button
          type="button"
          className="icon-btn inspector-close"
          onClick={onClose}
          aria-label="Close inspector"
        >
          ✕
        </button>
      </div>
      {tab === "activity" ? (
        <ActivityPanel
          audit={audit}
          approvalsPending={approvalsPending}
          onClose={onClose}
        />
      ) : (
        <div className="inspector-sources">
          <CitedSourcesPane />
        </div>
      )}
    </aside>
  );
}
