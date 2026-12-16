import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import ProactiveCard from "./ProactiveCard";

afterEach(() => cleanup());

describe("ProactiveCard (chunk 7)", () => {
  it("shows title and body as text only", () => {
    render(
      <ProactiveCard
        state={{ kind: "task", title: "<img src=x onerror=1>", body: "All copied." }}
      />,
    );
    expect(screen.getByText(/onerror/)).toBeTruthy();
    expect(screen.getByText("All copied.")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("empty body still renders the title", () => {
    render(<ProactiveCard state={{ kind: "task", title: "Done" }} />);
    expect(screen.getByText("Done")).toBeTruthy();
  });
});
