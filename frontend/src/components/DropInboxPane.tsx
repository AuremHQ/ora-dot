import { useState } from "react";

/** Drop Inbox — DESIGN APPROVED, not built. New files from the watched
 * folder land here as "Not read yet" until the owner reviews them.
 * Nothing in the inbox is silently added to Documents. The one item
 * shown is a clearly labelled example, not a real file. */
export default function DropInboxPane() {
  const [exampleGone, setExampleGone] = useState(false);
  const [exampleState, setExampleState] = useState<"new" | "accepted" | "dismissed">("new");

  return (
    <div className="section-inner">
      <h2>Drop Inbox</h2>
      <p className="hint">
        Files dropped into your watched folder arrive here first. Nothing
        is added to Documents until you accept it.
      </p>
      <div className="planned-note">
        <b>DESIGN APPROVED — not built yet.</b> No folder is watched yet.
        When the pilot ships, you will pick one folder here. The item
        below is an example, not a real file.
      </div>
      {!exampleGone && (
        <div className="card">
          <b>proposal-new.pdf</b>{" "}
          <span className="badge proposed">New intake — Not read yet</span>
          <span className="skill-tag">Example</span>
          <p className="hint" style={{ marginTop: 6 }}>
            Arrived just now · Not read yet · Watched folder: not chosen yet
          </p>
          {exampleState === "new" && (
            <div className="row">
              <button onClick={() => setExampleState("accepted")}>Accept into Documents</button>
              <button className="ghost" onClick={() => { setExampleState("dismissed"); setExampleGone(true); }}>
                Dismiss
              </button>
            </div>
          )}
          {exampleState === "accepted" && (
            <p className="hint" style={{ marginTop: 8 }}>
              Marked accepted in this preview — nothing was added to
              Documents yet, because the watched folder is not connected.
            </p>
          )}
        </div>
      )}
      {exampleGone && (
        <div className="empty">
          Inbox is empty. New files from your watched folder will appear
          here as “Not read yet”.
        </div>
      )}
    </div>
  );
}
