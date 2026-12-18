import { useEffect, useMemo, useRef } from "react";
import DOMPurify from "dompurify";
import hljs from "highlight.js";
import katex from "katex";
import { marked } from "marked";
import { copyTextToClipboard } from "../clipboard";
import "katex/dist/katex.min.css";
import "highlight.js/styles/github-dark.css";

/** Markdown for assistant answers: headings, bold/italic, lists,
 * links, blockquotes, tables with a Copy-table button, fenced code
 * blocks with a Copy-code button, and LaTeX ($…$ inline, $$…$$
 * display) rendered with KaTeX.
 *
 * Safety: marked output goes through DOMPurify before it ever
 * reaches the DOM — a model's reply is untrusted text, so no raw
 * HTML from it is rendered. Code highlighting runs after render
 * (highlight.js, dark code blocks in both themes). Copy is a
 * delegated click: the button never carries the code or table in
 * an attribute, it reads the rendered block's own text. All copies
 * go through the one clipboard engine (clipboard.ts, G8) — a
 * button says "Copied" only when the text actually landed.
 *
 * Honest limit: LaTeX inside fenced code blocks and inline code
 * is left alone (it is code, not maths), and a formula KaTeX cannot
 * parse is shown as its plain source text, never dropped. */

const MATH_TOKEN = "@@DOTMATH";

/** Reply-visualization normalisation (Teji screenshot 2026-12-17):
 * a long prompt came back wrapped in single backticks and rendered
 * as one monospace highlighted wall. Inline code is only for short
 * names, paths and commands. A long single-backtick span is either
 * code (→ fenced block with the Copy button) or prose (→ readable
 * paragraphs, numbered items on their own lines). A very long plain
 * paragraph is broken at sentence boundaries, and a long reply
 * with many sections collapses every section after the first.
 * Fenced blocks are never touched. */
const INLINE_CODE_MAX = 80;

function breakProse(text: string): string {
  // Numbered items ("1. ... 2. ...") each start a new paragraph.
  const numbered = text.replace(/\s+(?=\d{1,2}\.\s+[A-Z])/g, "\n\n");
  return numbered
    .split(/\n{2,}/)
    .map((block) => {
      if (block.length <= 700) return block;
      const sentences = block.match(/[^.!?]+[.!?]+["')\]]?\s*/g);
      if (!sentences || sentences.length < 3) return block;
      const chunks: string[] = [];
      let current = "";
      for (const sentence of sentences) {
        if (current && current.length + sentence.length > 380) {
          chunks.push(current.trim());
          current = "";
        }
        current += sentence;
      }
      if (current.trim()) chunks.push(current.trim());
      return chunks.join("\n\n");
    })
    .join("\n\n");
}

function looksLikeCode(text: string): boolean {
  const symbols = (text.match(/[{}();=<>[\]]/g) ?? []).length;
  return symbols >= 6 && /[{}();]/.test(text);
}

function normalizeTextSegment(segment: string): string {
  const unwrapped = segment.replace(
    new RegExp("`([^`\\n]{" + (INLINE_CODE_MAX + 1) + ",})`", "g"),
    (_m, inner: string) =>
      looksLikeCode(inner)
        ? `\n\n\`\`\`\n${inner.trim()}\n\`\`\`\n\n`
        : `\n\n${breakProse(inner.trim())}\n\n`,
  );
  return unwrapped
    .split(/\n{2,}/)
    .map((block) => {
      const trimmed = block.trim();
      // Only plain paragraphs get broken — headings, lists, tables,
      // quotes and fences keep their own structure.
      if (
        trimmed.length <= 700 ||
        /^[#>\-|`]/.test(trimmed) ||
        /\n\s*[-*|]/.test(block)
      ) {
        return block;
      }
      return breakProse(block);
    })
    .join("\n\n");
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function collapseSections(source: string): string {
  if (source.length <= 2500) return source;
  const lines = source.split("\n");
  let inFence = false;
  let headings = 0;
  for (const line of lines) {
    if (/^```/.test(line)) inFence = !inFence;
    else if (!inFence && /^#{2,3}\s+/.test(line)) headings += 1;
  }
  if (headings < 4) return source;
  const out: string[] = [];
  inFence = false;
  let seen = 0;
  let open = false;
  for (const line of lines) {
    if (/^```/.test(line)) inFence = !inFence;
    const heading = !inFence && line.match(/^#{2,3}\s+(.+)$/);
    if (heading) {
      seen += 1;
      if (seen > 1) {
        if (open) out.push("", "</details>", "");
        out.push(
          "<details>",
          `<summary>${escapeHtml(heading[1].trim())}</summary>`,
          "",
        );
        open = true;
        continue;
      }
    }
    out.push(line);
  }
  if (open) out.push("", "</details>");
  return out.join("\n");
}

/** Fence-aware split (Teji screenshot 2026-12-17 19:14): an
 * unclosed fence (reply cut mid-prompt) is still ONE code block
 * to end-of-text — never prose leaking out of the copy box.
 * Longer fences (````) keep inner ``` lines inside. */
export function splitFences(
  source: string,
): { code: boolean; text: string }[] {
  const parts: { code: boolean; text: string }[] = [];
  let buf: string[] = [];
  let fenceLen = 0;
  const flush = (code: boolean) => {
    if (buf.length) parts.push({ code, text: buf.join("\n") });
    buf = [];
  };
  for (const line of source.split("\n")) {
    const m = line.match(/^\s*(`{3,})/);
    if (!fenceLen && m) {
      flush(false);
      fenceLen = m[1].length;
      buf = [line];
    } else if (
      fenceLen && m && m[1].length >= fenceLen &&
      !line.trim().replace(/`/g, "")
    ) {
      buf.push(line);
      flush(true);
      fenceLen = 0;
    } else {
      buf.push(line);
    }
  }
  flush(fenceLen > 0);
  return parts;
}

/** Inline fence -> apni line (Teji video 2026-12-17 19:20):
 * model ne chunk prompt aise likha — '**CHUNK 1/3 (part 1)**
 * ```markdown # SCANNER ...' aur band bhi line ke beech me.
 * Fence line-start par nahi tha, box bana hi nahi, poora prompt
 * inline-code/plain wall ban gaya. Inline fence ko apni line
 * par lao; chhota mention ('``` code ```') untouched. */
export function normalizeInlineFences(source: string): string {
  const out: string[] = [];
  let inFence = false;
  let openedInline = false;
  for (const line of source.split("\n")) {
    if (!inFence) {
      if (/^\s*`{3,}/.test(line)) {
        inFence = true;
        openedInline = false;
        out.push(line);
        continue;
      }
      const m = line.match(/(`{3,})([A-Za-z][\w+-]*)?[ \t]*/);
      if (m && m.index !== undefined && m.index > 0 &&
          line.slice(0, m.index).trim()) {
        const rest = line.slice(m.index + m[0].length);
        const close = rest.indexOf("```");
        if (close >= 0 && close > 60) {
          out.push(line.slice(0, m.index).trimEnd());
          out.push(m[1] + (m[2] ?? ""));
          out.push(rest.slice(0, close).trim());
          out.push("```");
          const suffix = rest.slice(close + 3).trim();
          if (suffix) out.push(suffix);
          continue;
        }
        if (m[2] || rest.length > 60) {
          out.push(line.slice(0, m.index).trimEnd());
          out.push(m[1] + (m[2] ?? ""));
          if (rest.trim()) out.push(rest.trim());
          inFence = true;
          openedInline = true;
          continue;
        }
      }
      out.push(line);
    } else if (/^\s*`{3,}\s*$/.test(line)) {
      inFence = false;
      openedInline = false;
      out.push(line);
    } else if (openedInline && line.includes("```")) {
      const idx = line.indexOf("```");
      const before = line.slice(0, idx);
      const after = line.slice(idx + 3);
      if (before.trim()) out.push(before.trimEnd());
      out.push("```");
      if (after.trim()) out.push(after.trim());
      inFence = false;
      openedInline = false;
    } else {
      out.push(line);
    }
  }
  return out.join("\n");
}

export function normalizeReplyMarkdown(source: string): string {
  const normalized = splitFences(normalizeInlineFences(source))
    .map((part) => (part.code ? part.text : normalizeTextSegment(part.text)))
    .join("\n");
  return collapseSections(normalized);
}

function renderMath(source: string, displayMode: boolean): string {
  try {
    return katex.renderToString(source, {
      displayMode,
      throwOnError: false,
    });
  } catch {
    return displayMode ? `$$${source}$$` : `$${source}$`;
  }
}

/** Split the source into code and non-code segments, so maths is
 * only rendered outside code. Fenced blocks (```) and inline code
 * (`…`) are passed through untouched. */
function renderWithMath(source: string): string {
  const maths: string[] = [];
  const stash = (tex: string, displayMode: boolean): string => {
    maths.push(renderMath(tex, displayMode));
    return `${MATH_TOKEN}${maths.length - 1}@@`;
  };
  const renderText = (text: string): string =>
    text
      .replace(/\$\$([\s\S]+?)\$\$/g, (_m, tex) => stash(tex, true))
      .replace(/\$([^$\n]+?)\$/g, (_m, tex) => stash(tex, false));
  const joined = splitFences(source)
    .map((part) =>
      part.code
        ? part.text
        : part.text
            .split(/(`[^`\n]+?`)/g)
            .map((seg, i) => (i % 2 === 0 ? renderText(seg) : seg))
            .join(""),
    )
    .join("\n");
  const parsed = marked.parse(joined, { async: false, gfm: true }) as string;
  // Restore the rendered maths (KaTeX HTML) into the parsed output.
  // KaTeX output is our own trusted markup, so it goes back in
  // before sanitising — DOMPurify keeps its spans/MathML.
  return parsed.replace(/@@DOTMATH(\d+)@@/g, (_m, i) => maths[Number(i)] ?? "");
}

/** Wrap every fenced code block with a Copy button and every table
 * with a Copy-table button (G8). marked escapes code content, so
 * `</code></pre>` cannot appear inside a block and this replace is
 * safe; tables come from marked's own renderer, never from the
 * model's raw HTML (DOMPurify strips that first). */
function addCopyButtons(html: string): string {
  return html
    .replace(
      /<pre><code([^>]*)>/g,
      '<div class="codeblock"><button type="button" class="copy-code">Copy code</button><pre><code$1>',
    )
    .replace(/<\/code><\/pre>/g, "</code></pre></div>")
    .replace(
      /<table>/g,
      '<div class="tableblock"><button type="button" class="copy-table">Copy table</button><table>',
    )
    .replace(/<\/table>/g, "</table></div>");
}

/** A table as tab-separated plain text — pastes straight into a
 * spreadsheet or a document. */
function tableToTsv(table: Element): string {
  const rows: string[] = [];
  table.querySelectorAll("tr").forEach((tr) => {
    const cells: string[] = [];
    tr.querySelectorAll("th, td").forEach((cell) => {
      cells.push((cell.textContent ?? "").trim());
    });
    rows.push(cells.join("\t"));
  });
  return rows.join("\n");
}

export default function Markdown({ text }: { text: string }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const html = useMemo(() => {
    const withMath = renderWithMath(normalizeReplyMarkdown(text));
    const withButtons = addCopyButtons(withMath);
    return DOMPurify.sanitize(withButtons);
  }, [text]);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.querySelectorAll("pre code").forEach((block) => {
      if (!block.classList.contains("hljs")) {
        try {
          hljs.highlightElement(block as HTMLElement);
        } catch {
          // Highlighting is decoration — a failure must never hide
          // the code itself.
        }
      }
    });
  }, [html]);

  async function onClick(e: React.MouseEvent<HTMLDivElement>) {
    const target = e.target as HTMLElement;
    if (target.classList.contains("copy-code")) {
      const block = target.closest(".codeblock");
      const code = block?.querySelector("pre code")?.textContent ?? "";
      if (!code) return;
      const ok = await copyTextToClipboard(code);
      target.textContent = ok ? "Copied" : "Copy failed";
      window.setTimeout(() => {
        target.textContent = "Copy code";
      }, 1500);
      return;
    }
    if (target.classList.contains("copy-table")) {
      const block = target.closest(".tableblock");
      const table = block?.querySelector("table");
      if (!table) return;
      const tsv = tableToTsv(table);
      if (!tsv) return;
      const ok = await copyTextToClipboard(tsv);
      target.textContent = ok ? "Copied" : "Copy failed";
      window.setTimeout(() => {
        target.textContent = "Copy table";
      }, 1500);
    }
  }

  return (
    <div
      ref={ref}
      className="markdown"
      onClick={onClick}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
