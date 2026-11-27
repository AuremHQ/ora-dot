import { useState } from "react";
import type { Paragraph } from "docx";
import type { ChatMessage } from "../api/client";
import { messageExportText } from "./StructuredAnswer";

/** Clean export (Dot v2 chat table-stakes): the whole chat as
 * Markdown (.md — also what Notion imports), as a Word document
 * (.docx — opens in Word and Google Docs), or as PDF through the
 * browser's print dialog (print stylesheet shows only the thread).
 *
 * Nothing here claims a cloud export: every format is built on
 * this PC from the messages already on screen. The Markdown file
 * carries the chat title and date, and one section per message. */

function exportFileName(title: string, ext: string): string {
  const slug =
    title
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 40) || "ora-dot-chat";
  return `${slug}.${ext}`;
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function toMarkdown(chat: ChatMessage[], title: string): string {
  const lines: string[] = [
    `# ${title || "ORA Dot chat"}`,
    "",
    `Exported from ORA Dot on ${new Date().toLocaleString()}.`,
    "",
  ];
  for (const m of chat) {
    lines.push(m.role === "user" ? "## You" : "## Dot", "");
    lines.push(
      m.role === "user" ? m.content : messageExportText(m),
      "",
    );
  }
  return lines.join("\n");
}

async function toDocx(chat: ChatMessage[], title: string): Promise<Blob> {
  // docx is loaded on demand only, so the main bundle stays small —
  // the Word export is the only place it is ever needed.
  const { Document, HeadingLevel, Packer, Paragraph, TextRun } =
    await import("docx");
  const children: Paragraph[] = [
    new Paragraph({
      text: title || "ORA Dot chat",
      heading: HeadingLevel.TITLE,
    }),
    new Paragraph({
      children: [
        new TextRun(
          `Exported from ORA Dot on ${new Date().toLocaleString()}.`,
        ),
      ],
    }),
  ];
  for (const m of chat) {
    children.push(
      new Paragraph({
        text: m.role === "user" ? "You" : "Dot",
        heading: HeadingLevel.HEADING_2,
      }),
      new Paragraph({
        text: m.role === "user" ? m.content : messageExportText(m),
      }),
    );
  }
  const doc = new Document({
    sections: [{ children }],
  });
  return Packer.toBlob(doc);
}

export default function ChatExportMenu({
  chat,
  title,
  disabled,
}: {
  chat: ChatMessage[];
  title: string;
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function exportMarkdown() {
    downloadBlob(
      new Blob([toMarkdown(chat, title)], { type: "text/markdown" }),
      exportFileName(title, "md"),
    );
    setOpen(false);
  }

  async function exportDocx() {
    setBusy(true);
    setError("");
    try {
      const blob = await toDocx(chat, title);
      downloadBlob(blob, exportFileName(title, "docx"));
      setOpen(false);
    } catch (e) {
      setError(`Could not make the Word file: ${String(e)}`);
    } finally {
      setBusy(false);
    }
  }

  function exportPdf() {
    // Print stylesheet (styles.css @media print) shows only the
    // thread; the browser's "Save as PDF" makes the PDF.
    setOpen(false);
    document.title = exportFileName(title, "pdf").replace(/\.pdf$/, "");
    window.print();
  }

  return (
    <span className="export-menu">
      <button
        type="button"
        className="btn"
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        aria-expanded={open}
        aria-label="Export chat"
      >
        Export chat
      </button>
      {open && (
        <span className="export-choices" role="menu">
          <button type="button" onClick={() => void exportMarkdown()}>
            Markdown (.md) — also imports into Notion
          </button>
          <button
            type="button"
            onClick={() => void exportDocx()}
            disabled={busy}
          >
            Word (.docx) — opens in Word and Google Docs
          </button>
          <button type="button" onClick={exportPdf}>
            PDF — through the print dialog
          </button>
          {error && <span className="error">{error}</span>}
        </span>
      )}
    </span>
  );
}
