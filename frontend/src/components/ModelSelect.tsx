import type { ModelInfo } from "../api/client";

/**
 * Part E spec 21 + G28: the model picker. Each installed model
 * shows its own context window ("qwen3:8b · 8k ctx").
 *
 * It lives in its own component on purpose: the options are built
 * with a .map over the /api/models payload, and that map must run
 * in THIS component's render — a descendant of the chat
 * ErrorBoundary — not in App's render. A map that runs while
 * App's own function body executes throws ABOVE the boundary,
 * and no boundary can catch an error from the component that
 * renders it: the whole page whites out instead of the boundary
 * fallback (caught by Playwright, 2026-11-27). A null entry in
 * the payload is a broken response, not a state the picker
 * should silently swallow — it crashes here, the boundary
 * catches it, the sidebar stays up.
 */
export default function ModelSelect({
  models,
  value,
  onChange,
}: {
  models: ModelInfo[];
  value: string;
  onChange: (name: string) => void;
}) {
  return (
    <select
      className="model-select"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      aria-label="Model — the quant is part of the tag"
      title="Model — pick an installed model; the quant is part of the tag (qwen3:8b)"
    >
      {models.map((m) => {
        // Model selection (D-01): an embedding model cannot chat, so
        // it is shown but disabled — never pickable as the brain.
        // capabilities null (unknown) stays enabled: the backend
        // refuses a positive embedding-only signal at select time.
        const embeddingOnly =
          Array.isArray(m.capabilities) &&
          m.capabilities.includes("embedding") &&
          !m.capabilities.includes("completion");
        return (
          <option
            key={m.name}
            value={m.name}
            disabled={embeddingOnly}
          >
            {m.name}
            {/* Part E G28: each model shows its own window. */}
            {m.num_ctx ? ` · ${Math.round(m.num_ctx / 1024)}k ctx` : ""}
            {embeddingOnly ? " · embedding only" : ""}
          </option>
        );
      })}
    </select>
  );
}
