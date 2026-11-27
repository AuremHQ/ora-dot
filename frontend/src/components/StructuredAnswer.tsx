import type { ChatMessage, RunAction } from "../api/client";
import Markdown from "./Markdown";

/** One source the run actually used — taken from the run's own tool
 * calls, never invented. A search match carries its snippet; a file
 * read carries its path. */
export interface SourceCard {
  kind: "document" | "note" | "file";
  title: string;
  snippet?: string;
  path?: string;
  docId?: number;
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function asString(v: unknown): string | undefined {
  return typeof v === "string" && v.trim() ? v : undefined;
}

function asNumber(v: unknown): number | undefined {
  return typeof v === "number" ? v : undefined;
}

/** Build the source list from what the run really did. Reading tools
 * are search_documents, read_file and search_notes. Anything else
 * (shell, write_file, browser) is work, not a source. */
export function sourcesFromActions(actions?: RunAction[]): SourceCard[] {
  const out: SourceCard[] = [];
  const seen = new Set<string>();
  for (const a of actions ?? []) {
    const result = isRecord(a.result) ? a.result : null;
    if (!result || result.ok !== true) continue;
    if (a.tool === "search_documents" || a.tool === "search_notes") {
      const matches = Array.isArray(result.matches) ? result.matches : [];
      for (const m of matches) {
        if (!isRecord(m)) continue;
        const title = asString(m.title);
        if (!title) continue;
        const key = `doc:${title}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          kind: a.tool === "search_notes" ? "note" : "document",
          title,
          snippet: asString(m.snippet),
          path: asString(m.path),
          docId: asNumber(m.id),
        });
      }
    } else if (a.tool === "read_file") {
      const path = asString(result.path) ?? asString(a.args.path);
      if (!path) continue;
      const key = `file:${path}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const title = path.split("/").pop() || path;
      out.push({ kind: "file", title, path });
    }
  }
  return out;
}

/** Plain-text version of an answer, for Export. */
export function messageExportText(m: ChatMessage): string {
  const lines: string[] = [];
  const s = m.structured ?? null;
  if (s) {
    for (const [key, value] of Object.entries(s)) {
      if (typeof value === "string" && value.trim()) {
        lines.push(key === "answer" || key === "summary" ? value : `${key}: ${value}`);
      } else if (Array.isArray(value)) {
        for (const item of value) lines.push(`- ${String(item)}`);
      }
    }
  }
  if (lines.length === 0 && m.content.trim()) lines.push(m.content);
  const sources = sourcesFromActions(m.actions);
  if (sources.length > 0) {
    lines.push("", "Sources:");
    for (const src of sources) lines.push(`- ${src.title}`);
  } else {
    lines.push("", "Sources: none — this answer was given without reading a document.");
  }
  return lines.join("\n");
}

function renderField(key: string, value: unknown, i: number) {
  if (typeof value === "string") {
    if (!value.trim()) return null;
    if (key === "answer" || key === "summary") {
      return <Markdown key={i} text={value} />;
    }
    return (
      <p key={i}>
        <strong>{key}: </strong>
        {value}
      </p>
    );
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return null;
    return (
      <ul key={i}>
        {value.map((item, j) => (
          <li key={j}>{String(item)}</li>
        ))}
      </ul>
    );
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return (
      <p key={i}>
        <strong>{key}: </strong>
        {String(value)}
      </p>
    );
  }
  return null;
}

/** An assistant answer: structured fields rendered as Markdown
 * (tables, code, LaTeX included), plus the source cards for what
 * the run actually read. When the run made no reading-tool calls,
 * the answer is uncited — the parent renders it with the dashed
 * .uncited style and the "No sources" flag, so a guess never looks
 * sourced. */
export default function StructuredAnswer({
  message,
  onOpenDocument,
}: {
  message: ChatMessage;
  onOpenDocument?: (id: number) => void;
}) {
  const sources = sourcesFromActions(message.actions);
  const structured = message.structured ?? null;

  return (
    <>
      {structured ? (
        Object.entries(structured).map(([key, value], i) =>
          renderField(key, value, i),
        )
      ) : (
        <Markdown text={message.content} />
      )}
      {sources.length > 0 && (
        <div className="sources" aria-label="Sources">
          {sources.map((src, i) => (
            <div className="src" key={i}>
              <div className="src-title">
                {src.kind === "note" ? "Note: " : ""}
                {src.title}
              </div>
              {src.snippet && <div className="src-pass">{src.snippet}</div>}
              {src.path && <div className="src-pass">{src.path}</div>}
              {src.docId !== undefined && onOpenDocument && (
                <button
                  type="button"
                  className="src-link"
                  onClick={() => onOpenDocument(src.docId as number)}
                >
                  Document kholo
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </>
  );
}
