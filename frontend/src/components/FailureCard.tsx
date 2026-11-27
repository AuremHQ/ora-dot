import { useState } from "react";
import type { ModelInfo, RunFailure } from "../api/client";

/**
 * Part E spec 8 / spec 20: the failure card. Every failure gets, in
 * the thread under the failed thing: what happened (plain) + what
 * is safe + one button. The prompt is preserved — Retry resends it
 * without retyping. No blame words, no bare codes in the headline
 * (the technical detail hides behind Details). Amber for paused,
 * not red — a failure is a pause, not a disaster. Never a toast
 * for an error: the card IS the error surface.
 *
 * Second failure of the same prompt changes the offer: the primary
 * button becomes "Try another way" and the text says so plainly.
 * The Ollama-down card (spec 20) is the same card with its three
 * actions: Open Ollama / Retry / Use a different model.
 *
 * Nothing here steals focus or auto-focuses a button — the user
 * taps what they want.
 */
export default function FailureCard({
  failure,
  ollamaUrl,
  models,
  currentModel,
  onRetry,
  onRetryWithModel,
  onEditPrompt,
}: {
  failure: RunFailure;
  ollamaUrl: string;
  models: ModelInfo[];
  currentModel: string;
  onRetry: (prompt: string) => void;
  onRetryWithModel: (prompt: string, model: string) => void;
  onEditPrompt: (prompt: string) => void;
}) {
  const [showAnotherWay, setShowAnotherWay] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const prompt = failure.prompt ?? "";
  const attempts = failure.attempts ?? 1;
  const secondTime = attempts >= 2;
  const isOllamaDown = failure.kind === "ollama_down";
  const others = models.filter((m) => m.name !== currentModel);

  return (
    <div className="failure-card" role="status">
      <b>{failure.title}</b>
      <p>{failure.safe}</p>
      {secondTime && (
        <p>
          That didn&apos;t work twice — try a different model, or
          shorten the message.
        </p>
      )}
      <div className="failure-actions">
        {isOllamaDown && (
          <a
            className="btn"
            href={ollamaUrl}
            target="_blank"
            rel="noreferrer"
          >
            Open Ollama
          </a>
        )}
        {prompt && (
          <button
            type="button"
            className={secondTime && !isOllamaDown ? "btn" : "btn primary"}
            onClick={() => onRetry(prompt)}
          >
            Retry
          </button>
        )}
        {isOllamaDown ? (
          <button
            type="button"
            className="btn"
            onClick={() => setShowModels((v) => !v)}
          >
            Use a different model
          </button>
        ) : (
          <button
            type="button"
            className={secondTime ? "btn primary" : "btn"}
            onClick={() => setShowAnotherWay((v) => !v)}
          >
            Try another way
          </button>
        )}
        <details className="failure-details">
          <summary>Details</summary>
          <p>{failure.detail}</p>
          <p>Kind: {failure.kind}</p>
        </details>
      </div>
      {(showAnotherWay || showModels) && (
        <div className="failure-another">
          {others.length > 0 ? (
            <>
              <p>Switch model and retry with the same message:</p>
              <div className="failure-actions">
                {others.map((m) => (
                  <button
                    key={m.name}
                    type="button"
                    className="btn"
                    onClick={() => prompt && onRetryWithModel(prompt, m.name)}
                  >
                    {m.name}
                    {m.num_ctx
                      ? ` · ${Math.round(m.num_ctx / 1024)}k ctx`
                      : ""}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <p>No other model is installed.</p>
          )}
          {prompt && !isOllamaDown && (
            <button
              type="button"
              className="btn"
              onClick={() => onEditPrompt(prompt)}
            >
              Edit message
            </button>
          )}
        </div>
      )}
    </div>
  );
}
