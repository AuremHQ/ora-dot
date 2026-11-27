import { useState } from "react";

/** First-run guided onboarding (Dot v2 chat table-stakes): a short
 * tour the first time Dot is used after setup. Five plain-language
 * steps, Next / Back / Skip — and it never appears again once
 * finished or skipped (localStorage flag). A "Show the tour again"
 * button in the Profile pane can bring it back; the flag is only
 * ever set on this PC. */

export const ONBOARDING_KEY = "ora-dot-onboarded-v1";

const STEPS: { title: string; body: string }[] = [
  {
    title: "Ask Dot anything",
    body: "Type a question below and press Send. Dot answers from this PC — nothing leaves the computer. If Ollama is down, the chat says so plainly instead of making up a reply.",
  },
  {
    title: "Give Dot your documents",
    body: "Drop a .txt or .md file into the chat (or tap +). It becomes a Document Dot can cite — answers show the source they came from, and an answer without a source is marked clearly.",
  },
  {
    title: "Dot asks before it changes anything",
    body: "When Dot wants to change, move or create something, it shows an action card first. Nothing runs until you tap Approve. Deleting always asks twice.",
  },
  {
    title: "Make chats yours",
    body: "Every chat gets a short title by itself. Put chats in Projects (folders) from the bar above the thread, save prompts you reuse with the Prompts button, and tell Dot how to answer in Profile → Custom instructions.",
  },
  {
    title: "Copy, edit, try again",
    body: "Every message has a Copy button. Your own messages can be edited — Dot re-runs the turn from your edited text. An answer you don't like has a Regenerate button that tries again with the same history.",
  },
];

export default function Onboarding({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState(0);

  function finish() {
    try {
      window.localStorage.setItem(ONBOARDING_KEY, "1");
    } catch {
      // Storage unavailable — the tour still closes this session.
    }
    onDone();
  }

  const last = step === STEPS.length - 1;
  return (
    <div className="onboarding-backdrop" role="dialog" aria-label="Welcome tour">
      <div className="onboarding-card">
        <h2>Welcome to ORA Dot</h2>
        <p className="hint">
          Step {step + 1} of {STEPS.length}
        </p>
        <h3>{STEPS[step].title}</h3>
        <p>{STEPS[step].body}</p>
        <div className="row onboarding-actions">
          {step > 0 && (
            <button
              type="button"
              className="btn"
              onClick={() => setStep((s) => s - 1)}
            >
              Back
            </button>
          )}
          <button
            type="button"
            className="btn primary"
            onClick={() => (last ? finish() : setStep((s) => s + 1))}
          >
            {last ? "Start chatting" : "Next"}
          </button>
          <button type="button" className="btn" onClick={finish}>
            Skip the tour
          </button>
        </div>
      </div>
    </div>
  );
}
