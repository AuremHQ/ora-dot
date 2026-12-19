import { describe, expect, it } from "vitest";
import type { TraceEntry } from "./client";

// Regression (18 Dec, PR #385): backend trace.py bhejta hai
// status "missing" (file abhi hai hi nahi — quiet fact, failure nahi)
// aur App.tsx use compare karta hai, par TraceEntry type me
// "missing" tha hi nahi — deploy build TS2367 par fail hua.
// Ye assignment type-level proof hai: type se "missing" hata to
// `tsc -b` (npm run build) yahin fail hoga.
describe("TraceEntry status", () => {
  it("missing status type me hai (backend trace.py ke saath)", () => {
    const entry: TraceEntry = {
      tool: "read_file",
      label: "Read engine/comparator.py",
      status: "missing",
      error: "file does not exist yet",
    };
    expect(entry.status).toBe("missing");
  });

  it("baaki status bhi waisi hi hain", () => {
    const statuses: TraceEntry["status"][] = [
      "running",
      "done",
      "failed",
      "missing",
    ];
    expect(statuses).toHaveLength(4);
  });
});
