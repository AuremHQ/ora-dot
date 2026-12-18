import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { AutonomyDigest as Digest } from "../api/client";
import AutonomyDigest from "./AutonomyDigest";

afterEach(cleanup);

const full: Digest = {
  mode: "AUTO",
  lanes_enabled: true,
  kill_switch: false,
  auto_ops: 3,
  merges_today: 1,
  breaker: { reverts_24h: 0 },
  undo_window: {
    hours: 24,
    items: [
      { name: "report.md", undo_ref: "undo:abc123", time: 1797590000 },
    ],
  },
  lines: [
    "auto-save",
    "auto-merge [EVIDENCE: LOCAL-ONLY (CI unavailable)]",
    "auto-deploy",
  ],
};

describe("AutonomyDigest", () => {
  it("shows auto-ops count, short list and evidence label", () => {
    render(<AutonomyDigest digest={full} error="" />);
    expect(screen.getByText(/Auto-ops today: 3/)).toBeTruthy();
    expect(screen.getByText(/auto-merge/)).toBeTruthy();
    expect(
      screen.getByText(/EVIDENCE: LOCAL-ONLY \(CI unavailable\)/),
    ).toBeTruthy();
    expect(screen.getByText(/Merges today: 1/)).toBeTruthy();
  });

  it("shows breaker state honestly", () => {
    render(<AutonomyDigest digest={full} error="" />);
    expect(screen.getByText(/Breaker: OK \(0 reverts in 24 hours\)/)).toBeTruthy();
    cleanup();
    render(
      <AutonomyDigest
        digest={{ ...full, breaker: { reverts_24h: 2 } }}
        error=""
      />,
    );
    expect(screen.getByText(/Breaker: 2 reverts in the last 24 hours/)).toBeTruthy();
  });

  it("shows undo-window items with undo ref, no fake undo button", () => {
    render(<AutonomyDigest digest={full} error="" />);
    expect(screen.getByText(/Undo window \(24 hours\)/)).toBeTruthy();
    expect(screen.getByText(/report\.md/)).toBeTruthy();
    expect(screen.getByText(/undo:abc123/)).toBeTruthy();
    // The backend has no autonomy undo API endpoint — there must
    // be no fake button.
    expect(screen.queryByRole("button", { name: /undo/i })).toBeNull();
  });

  it("honest empty state when no auto-ops yet", () => {
    render(
      <AutonomyDigest
        digest={{
          ...full,
          auto_ops: 0,
          merges_today: 0,
          lines: [],
          undo_window: { hours: 24, items: [] },
        }}
        error=""
      />,
    );
    expect(screen.getByText(/No auto-op yet/)).toBeTruthy();
    expect(screen.getByText(/Nothing in the undo window\./)).toBeTruthy();
  });

  it("caps the short list and says how many more", () => {
    const lines = Array.from({ length: 9 }, (_, i) => `auto-op-${i}`);
    render(
      <AutonomyDigest
        digest={{ ...full, auto_ops: 9, lines }}
        error=""
      />,
    );
    expect(screen.getByText(/auto-op-0/)).toBeTruthy();
    expect(screen.queryByText(/auto-op-8/)).toBeNull();
    expect(screen.getByText(/\+4 more/)).toBeTruthy();
  });

  it("loading and error states, no fake data", () => {
    render(<AutonomyDigest digest={null} error="" />);
    expect(screen.getByText(/Loading the digest…/)).toBeTruthy();
    cleanup();
    render(<AutonomyDigest digest={null} error="HTTP 500" />);
    expect(screen.getByText(/Could not load the digest: HTTP 500/)).toBeTruthy();
    expect(screen.queryByText(/auto-ops: 0/)).toBeNull();
  });
});
