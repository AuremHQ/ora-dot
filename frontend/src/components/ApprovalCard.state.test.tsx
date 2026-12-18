import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ApprovalCard from "./ApprovalCard";
import type { Approval } from "../api/client";

afterEach(() => cleanup());

function make(over: Partial<Approval>): Approval {
  return {
    id: 7,
    kind: "change",
    tool: "shell",
    args: { command: "curl localhost" },
    what: "Run: curl localhost",
    why: "",
    files: [],
    total_bytes: 0,
    status: "executed",
    confirmations: 1,
    confirmations_required: 1,
    source: "chat",
    run_id: "r1",
    conversation_id: "c1",
    undo_until: null,
    undoable: false,
    created_at: "2026-12-16T00:00:00Z",
    ...over,
  };
}

const noop = () => undefined;

function show(a: Approval, extra: Record<string, unknown> = {}) {
  return render(
    <ApprovalCard approval={a} onApprove={noop} onReject={noop} onUndo={noop} {...extra} />,
  );
}

describe("ApprovalCard final states (AR-5)", () => {
  it("executed + ok: says executed with a one-line result", () => {
    show(make({ result_ok: true, result: { ok: true, stdout: "hello\nsecond line" } }));
    expect(screen.getByText(/Approved — Run: curl localhost/)).toBeTruthy();
    expect(screen.getByText(/hello/)).toBeTruthy();
    expect(screen.queryByText(/second line/)).toBeNull();
    expect(screen.queryByText(/Failed/)).toBeNull();
  });

  it("executed but the run failed: says FAILED with the reason, not approved-ok", () => {
    show(make({ result_ok: false, result: { ok: false, error: "connection refused" } }));
    expect(screen.getByText(/Failed — Run: curl localhost/)).toBeTruthy();
    expect(screen.getByText(/connection refused/)).toBeTruthy();
  });

  it("a decided card has no Approve or Deny button to click again", () => {
    show(make({ result_ok: true, result: { ok: true } }));
    expect(screen.queryByRole("button", { name: /^approve/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /deny/i })).toBeNull();
  });

  it("see in chat: shown only when the caller can open the chat, and calls it", () => {
    const open = vi.fn();
    show(make({ result_ok: true, result: { ok: true } }), { onSeeInChat: open });
    fireEvent.click(screen.getByRole("button", { name: /see in chat/i }));
    expect(open).toHaveBeenCalledWith("c1");
    cleanup();
    show(make({ result_ok: true, result: { ok: true } }));
    expect(screen.queryByRole("button", { name: /see in chat/i })).toBeNull();
  });

  it("no see-in-chat link without a conversation id", () => {
    show(make({ conversation_id: null, result_ok: true, result: { ok: true } }), {
      onSeeInChat: vi.fn(),
    });
    expect(screen.queryByRole("button", { name: /see in chat/i })).toBeNull();
  });

  it("result text is shown as text, never as markup", () => {
    show(make({ result_ok: true, result: { ok: true, stdout: "<img src=x onerror=alert(1)>" } }));
    expect(document.querySelector("img")).toBeNull();
  });

  it("an old row with no recorded outcome still reads as approved", () => {
    show(make({}));
    expect(screen.getByText(/Approved — Run: curl localhost/)).toBeTruthy();
    expect(screen.queryByText(/Failed/)).toBeNull();
  });

  it("rejected card still reads Denied", () => {
    show(make({ status: "rejected" }));
    expect(screen.getByText(/Denied — Run: curl localhost/)).toBeTruthy();
  });
});

import { approveOutcome } from "./ApprovalCard";

describe("approveOutcome (what the app tells the user after a click)", () => {
  it("success only when it ran ok", () => {
    const o = approveOutcome({ ok: true, approval: make({ result_ok: true, result: { ok: true } }) });
    expect(o.kind).toBe("success");
    expect(o.text).toMatch(/Successfully done/);
  });
  it("a failed run is NEVER called successful", () => {
    const o = approveOutcome({
      ok: true,
      approval: make({ result_ok: false, result: { ok: false, error: "no such file" } }),
    });
    expect(o.kind).toBe("error");
    expect(o.text).not.toMatch(/Successfully done/);
    expect(o.text).toMatch(/failed/i);
    expect(o.text).toMatch(/no such file/);
  });
  it("a second click on a finished card says already executed, nothing re-ran", () => {
    const o = approveOutcome({ ok: false, error: "approval is already executed" });
    expect(o.kind).toBe("info");
    expect(o.text).toMatch(/already executed/i);
    expect(o.text).toMatch(/not run again/i);
  });
  it("any other error is passed on as an error", () => {
    const o = approveOutcome({ ok: false, error: "approval 9 not found" });
    expect(o.kind).toBe("error");
    expect(o.text).toMatch(/not found/);
  });
  it("first delete confirmation is not a success", () => {
    const o = approveOutcome({
      ok: true,
      approval: make({ status: "awaiting_second", kind: "delete" }),
      note: "First confirmation recorded — confirm once more to delete.",
    });
    expect(o.kind).toBe("info");
  });
  it("approval #133: no repeated numbered steps in the banner, no raw cmd error", () => {
    const o = approveOutcome({
      ok: true,
      approval: make({
        result_ok: false,
        what:
          "Run command: cd C:\\Users\\tejis && git clone " +
          "https://github.com/AuremHQ/Aurem.git aurem-fix 2>&1 | head -5\n" +
          "1) cd C:\\Users\\tejis\n" +
          "2) git clone https://github.com/AuremHQ/Aurem.git aurem-fix 2>&1\n" +
          "3) head -5\n(up to 120s)",
        result: {
          ok: false,
          stderr:
            "'head' is not recognized as an internal or external command,",
        },
      }),
    });
    expect(o.kind).toBe("error");
    expect(o.text).not.toContain("1) cd");
    expect(o.text).not.toContain("is not recognized");
    expect(o.text).toContain("PowerShell");
    expect(o.text.length).toBeLessThan(260);
  });
  it("approval #137: no raw ParserError in the banner, plain meaning instead", () => {
    const o = approveOutcome({
      ok: true,
      approval: make({
        result_ok: false,
        what: "Run command: Get-Content api.js | ForEach-Object { $_.Line }",
        result: {
          ok: false,
          stderr:
            "At line:1 char:192 An expression was expected after '('. " +
            "CategoryInfo : ParserError ExpectedExpression",
        },
      }),
    });
    expect(o.kind).toBe("error");
    expect(o.text).not.toContain("ParserError");
    expect(o.text).not.toContain("ExpectedExpression");
    expect(o.text).toContain("PowerShell");
  });
});

describe("ApprovalCard glow halo (Teji 2026-12-18)", () => {
  it("Approve click adds the glow halo class to the card, double-click approves only once", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-18T00:20:00Z"));
    const onApprove = vi.fn();
    const { container } = render(
      <ApprovalCard
        approval={make({ status: "pending" })}
        onApprove={onApprove}
        onReject={noop}
        onUndo={noop}
      />,
    );
    vi.setSystemTime(new Date("2026-12-18T00:20:01Z")); // input guard paar
    const btn = screen.getByRole("button", { name: /^Approve$/ });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(container.querySelector("article.approval-glow")).toBeTruthy();
    vi.useRealTimers();
  });

  it("Deny gets no glow", () => {
    const onReject = vi.fn();
    const { container } = render(
      <ApprovalCard
        approval={make({ status: "pending" })}
        onApprove={noop}
        onReject={onReject}
        onUndo={noop}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Deny$/ }));
    fireEvent.click(screen.getByRole("button", { name: /Confirm deny/ }));
    expect(onReject).toHaveBeenCalledTimes(1);
    expect(container.querySelector("article.approval-glow")).toBeNull();
  });
});
