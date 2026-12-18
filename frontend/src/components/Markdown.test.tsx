// Reply-visualization tests (Teji screenshot 2026-12-17): a long
// prompt came back as one monospace highlighted wall — the model
// wrapped the whole prose block in single backticks, so it rendered
// as inline code. Inline code is for short names/paths only; long
// prose must render as readable paragraphs, long code as a fenced
// block with the Copy button, and a long multi-section reply gets
// collapsible sections after the first.

import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import Markdown from "./Markdown";

afterEach(() => cleanup());

const LONG_PROSE =
  "OPERATING RULES — inhe har reply par maano. " +
  "1. CHAT-ONLY OUTPUT: tumhara har jawab sirf is chat window me " +
  "print hoga, koi reply ya list local file me save mat karo jab " +
  "tak main khud save karo na bolun. " +
  "2. AGAR FILE BANANE KI KOSHISH KARO: pehle poora content chat me " +
  "print karo, phir poochho kya ise file me save karun, bina mere " +
  "haan ke save mat karo. " +
  "3. KAAM KA TAREKA: pehle samjho, ambiguity ho to ek precise " +
  "sawal poochho, guess mat karo, sirf real output claim karo.";

describe("Markdown reply visualization", () => {
  it("long prose in single backticks is not an inline-code wall", () => {
    const { container } = render(
      <Markdown text={`Ye raha prompt: \`${LONG_PROSE}\``} />,
    );
    // No inline <code> may carry the whole prose block.
    const codes = [...container.querySelectorAll("code")];
    for (const code of codes) {
      expect((code.textContent ?? "").length).toBeLessThan(120);
    }
    // It reads as paragraphs, numbered items on their own lines.
    const paras = container.querySelectorAll("p, li");
    expect(paras.length).toBeGreaterThan(2);
    expect(container.textContent).toContain("CHAT-ONLY OUTPUT");
  });

  it("short inline code stays inline code", () => {
    const { container } = render(
      <Markdown text="File `backend/ora_dot/agent.py` kholo, phir `npm test` chalao." />,
    );
    const codes = [...container.querySelectorAll("code")].map(
      (c) => c.textContent,
    );
    expect(codes).toContain("backend/ora_dot/agent.py");
    expect(codes).toContain("npm test");
  });

  it("long code-like inline span becomes a fenced block with Copy", () => {
    const code =
      "const total = items.filter((x) => x.active).reduce((sum, x) => sum + x.price * x.qty, 0); console.log(total);";
    const { container } = render(<Markdown text={`Code: \`${code}\``} />);
    expect(container.querySelector(".codeblock pre code")).not.toBeNull();
    expect(container.querySelector("button.copy-code")).not.toBeNull();
  });

  it("a very long plain paragraph is broken into paragraphs", () => {
    const sentence =
      "Ye ek lamba jawab hai jo bina paragraph break ke ek hi block " +
      "me aa gaya hai aur padhna mushkil ho raha hai. ";
    const { container } = render(<Markdown text={sentence.repeat(12)} />);
    expect(container.querySelectorAll("p").length).toBeGreaterThan(2);
  });

  it("headings, bold, lists and tables still render", () => {
    const md = [
      "## Result",
      "",
      "**Done** hai.",
      "",
      "- pehla",
      "- dusra",
      "",
      "| Item | State |",
      "| --- | --- |",
      "| G2 | blocked |",
    ].join("\n");
    const { container } = render(<Markdown text={md} />);
    expect(container.querySelector("h2")?.textContent).toContain("Result");
    expect(container.querySelector("strong")?.textContent).toBe("Done");
    expect(container.querySelectorAll("li").length).toBe(2);
    expect(container.querySelector("table")).not.toBeNull();
    expect(container.querySelector("button.copy-table")).not.toBeNull();
  });

  it("long multi-section reply collapses sections after the first", () => {
    const body = "Detail line jo section ko lamba karti hai. ".repeat(30);
    const md = [
      "## Pehla",
      body,
      "## Dusra",
      body,
      "## Teesra",
      body,
      "## Chautha",
      body,
    ].join("\n\n");
    const { container } = render(<Markdown text={md} />);
    const details = container.querySelectorAll("details");
    expect(details.length).toBeGreaterThanOrEqual(2);
    expect(container.querySelector("summary")?.textContent).toContain(
      "Dusra",
    );
  });

  it("short reply gets no collapsible wrapper", () => {
    const { container } = render(<Markdown text="## Hi\n\nChhota jawab." />);
    expect(container.querySelectorAll("details").length).toBe(0);
  });
});

describe("copy box never broken (Teji screenshot 2026-12-17 19:14)", () => {
  it("unclosed fence stays one code block, nothing leaks to prose", () => {
    const body = Array.from(
      { length: 80 },
      (_, i) => `${i + 1}. Rule ${i + 1} check karo.`,
    ).join("\n");
    const { container } = render(
      <Markdown
        text={"Copy kar lo:\n\n```markdown\n# SCANNER\n" + body +
          "\nAKHRI LINE kabhi na kate."}
      />,
    );
    const code = container.querySelector(".codeblock pre code");
    expect(code).not.toBeNull();
    expect(code?.textContent).toContain("AKHRI LINE");
    expect(code?.textContent).toContain("Rule 80");
    expect(container.querySelector("button.copy-code")).not.toBeNull();
  });
});

describe("inline fence chunk = one copy box (Teji video 2026-12-17 19:20)", () => {
  it("fence in middle of line still makes a copy box, no plain wall", () => {
    const body = Array.from(
      { length: 30 },
      (_, i) => `${i + 1}. Rule ${i + 1}: evidence do, guess banned hai.`,
    ).join("\n");
    const text =
      "Neeche chunk 1/3 hai: **CHUNK 1/3 (part 1)** " +
      "```markdown # SCANNER — SYSTEM INSTRUCTIONS (v2)\n" +
      body +
      "\nAKHRI LINE chunk ki. ``` **Chunk 2/3 ke liye \"next\" bolo.**";
    const { container } = render(<Markdown text={text} />);
    const code = container.querySelector(".codeblock pre code");
    expect(code).not.toBeNull();
    expect(code?.textContent).toContain("# SCANNER");
    expect(code?.textContent).toContain("Rule 30");
    expect(code?.textContent).toContain("AKHRI LINE");
    expect(code?.textContent).not.toContain("Chunk 2/3");
    expect(container.querySelector("button.copy-code")).not.toBeNull();
    expect(container.textContent).toContain("Chunk 2/3");
    // No inline-code wall: every inline code span stays short.
    for (const c of container.querySelectorAll("p code, li code")) {
      expect((c.textContent ?? "").length).toBeLessThan(120);
    }
  });
});
