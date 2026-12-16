import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import SettingsHub from "./SettingsHub";

afterEach(cleanup);
const r = (anchor?: string) =>
  render(
    <SettingsHub
      initialAnchor={anchor}
      render={(item) => <div data-testid="body">{item.anchor}</div>}
    />,
  );

describe("SettingsHub", () => {
  it("opens General first and shows 7 group buttons", () => {
    r();
    expect(screen.getByTestId("body").textContent).toBe("settings.general.settings");
    expect(screen.getByRole("navigation", { name: "Settings groups" }).querySelectorAll("button").length).toBe(7);
  });
  it("opens a given anchor", () => {
    r("settings.automation.goals");
    expect(screen.getByTestId("body").textContent).toBe("settings.automation.goals");
  });
  it("group click opens its first item", () => {
    r();
    fireEvent.click(screen.getByRole("button", { name: "Library" }));
    expect(screen.getByTestId("body").textContent).toBe("settings.library.documents");
  });
  it("search + Enter opens the hit and focuses the anchor", () => {
    r();
    const box = screen.getByRole("combobox", { name: "Search settings" });
    fireEvent.change(box, { target: { value: "vault" } });
    expect(screen.getAllByRole("option").length).toBeGreaterThan(0);
    fireEvent.keyDown(box, { key: "Enter" });
    expect(screen.getByTestId("body").textContent).toBe("settings.connections.vault");
    expect(screen.getByTestId("settings-main").id).toBe("settings.connections.vault");
  });
  it("arrows move the highlight; Esc clears", () => {
    r();
    const box = screen.getByRole("combobox", { name: "Search settings" });
    fireEvent.change(box, { target: { value: "s" } });
    const n = screen.getAllByRole("option").length;
    expect(n).toBeGreaterThan(1);
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(screen.getAllByRole("option")[1].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
  });
  it("Devices is reachable: Connections group shows a Devices tab", () => {
    r();
    fireEvent.click(screen.getByRole("button", { name: "Connections" }));
    fireEvent.click(screen.getByRole("button", { name: "Devices" }));
    expect(screen.getByTestId("body").textContent).toBe(
      "settings.connections.devices",
    );
  });
  it("group and item tabs use the styled settings-nav pills", () => {
    r();
    // Without this class the tabs render as plain unstyled buttons
    // and the groups (Connections -> Devices) are easy to miss.
    expect(
      screen.getByRole("navigation", { name: "Settings groups" }).className,
    ).toContain("settings-nav");
    fireEvent.click(screen.getByRole("button", { name: "Connections" }));
    expect(
      screen.getByRole("navigation", { name: "Connections sections" })
        .className,
    ).toContain("settings-nav");
  });
  it("no match shows a plain message, no crash", () => {
    r();
    fireEvent.change(screen.getByRole("combobox", { name: "Search settings" }), { target: { value: "qqqq" } });
    expect(screen.getByText(/Nothing matches/)).toBeTruthy();
  });
});
