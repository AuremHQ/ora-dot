import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { NeedsSetupButtons } from "./NeedsSetupButtons";

const gmail = { service: "gmail", section: "connectors", label: "Connect Gmail" };

describe("NeedsSetupButtons", () => {
  it("renders nothing for empty or undefined", () => {
    const { container, rerender } = render(
      <NeedsSetupButtons items={[]} onOpen={() => {}} />,
    );
    expect(container.firstChild).toBeNull();
    rerender(<NeedsSetupButtons items={undefined} onOpen={() => {}} />);
    expect(container.firstChild).toBeNull();
  });

  it("one button per service, click opens its section", () => {
    const onOpen = vi.fn();
    render(
      <NeedsSetupButtons
        items={[gmail, { service: "github", section: "vault", label: "Add GitHub token" }]}
        onOpen={onOpen}
      />,
    );
    fireEvent.click(screen.getByText("Connect Gmail"));
    expect(onOpen).toHaveBeenCalledWith("connectors");
    fireEvent.click(screen.getByText("Add GitHub token"));
    expect(onOpen).toHaveBeenLastCalledWith("vault");
  });

  it("ignores malformed entries and renders labels as text, not HTML", () => {
    const evil = { service: "x", section: "connectors", label: "<img src=x onerror=alert(1)>" };
    const { container } = render(
      <NeedsSetupButtons
        items={[evil, null as never, { service: "y" } as never]}
        onOpen={() => {}}
      />,
    );
    expect(container.querySelectorAll("button").length).toBe(1);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
  });
});
