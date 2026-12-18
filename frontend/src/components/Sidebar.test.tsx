import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Sidebar from "./Sidebar";
import { clearBrowserCacheAndReload } from "../cacheClear";

vi.mock("../cacheClear", () => ({
  clearBrowserCacheAndReload: vi.fn(async () => undefined),
}));

afterEach(() => cleanup());

function mount(over: Partial<React.ComponentProps<typeof Sidebar>> = {}) {
  const onSelect = vi.fn();
  const onOpenSettings = vi.fn();
  render(
    <Sidebar
      section="chat"
      onSelect={onSelect}
      onOpenSettings={onOpenSettings}
      approvalsPending={0}
      inboxNew={0}
      activeRuns={0}
      ownerName="T"
      collapsed={false}
      {...over}
    />,
  );
  return { onSelect, onOpenSettings };
}
const names = () =>
  Array.from(document.querySelectorAll("nav button, .side-foot button")).map(
    (b) => b.getAttribute("aria-label"),
  );

describe("Sidebar nav shrink (chunk 2b)", () => {
  it("shows Chat, Drop Inbox, Approvals and the Settings gear only", () => {
    mount();
    expect(names()).toEqual(["Chat", "Drop Inbox", "Approvals", "Settings"]);
  });
  it("Browser entry appears last when runs are active, with a count", () => {
    mount({ activeRuns: 2 });
    expect(names()).toEqual([
      "Chat",
      "Drop Inbox",
      "Approvals",
      "Browser",
      "Settings",
    ]);
    expect(screen.getByLabelText("Browser").textContent).toContain("2");
  });
  it("Browser entry stays visible while its section is open", () => {
    mount({ section: "browser-agent", activeRuns: 0 });
    expect(names()).toContain("Browser");
  });
  it("approvals and inbox badges stay", () => {
    mount({ approvalsPending: 3, inboxNew: 4 });
    expect(screen.getByLabelText("Approvals").textContent).toContain("3");
    expect(screen.getByLabelText("Drop Inbox").textContent).toContain("4");
  });
  it("rail shows the same entries with rail badges", () => {
    mount({ collapsed: true, activeRuns: 1, approvalsPending: 2 });
    expect(names()).toEqual([
      "Chat",
      "Drop Inbox",
      "Approvals",
      "Browser",
      "Settings",
    ]);
    expect(document.querySelectorAll(".rail-count").length).toBe(2);
  });
  it("clicking sends the id, gear opens settings", () => {
    const { onSelect, onOpenSettings } = mount({ activeRuns: 1 });
    fireEvent.click(screen.getByLabelText("Browser"));
    expect(onSelect).toHaveBeenCalledWith("browser-agent");
    fireEvent.click(screen.getByLabelText("Settings"));
    expect(onOpenSettings).toHaveBeenCalled();
  });
  it("brand shows Teji's Dot logo, rail keeps the logo alone", () => {
    mount();
    const logo = document.querySelector(".brand-logo");
    expect(logo?.getAttribute("src")).toBe("/icon-192.png");
    expect(document.querySelector(".brand")?.textContent).toContain("ORA Dot");
    cleanup();
    mount({ collapsed: true });
    expect(document.querySelector(".brand-logo")).not.toBeNull();
    expect(document.querySelector(".brand")?.textContent).not.toContain("ORA Dot");
  });
  it("teddy logo is a cache-clear + refresh button (Teji 02:06)", () => {
    mount();
    const btn = screen.getByLabelText("Cache clear + refresh");
    expect(btn.tagName).toBe("BUTTON");
    expect(btn.getAttribute("title")).toBe("Cache clear + refresh");
    expect(btn.querySelector(".brand-logo")).not.toBeNull();
    fireEvent.click(btn);
    expect(clearBrowserCacheAndReload).toHaveBeenCalledTimes(1);
    // Feedback: teddy ghumta hai + text badalta hai, reload se pehle.
    expect(btn.className).toContain("brand-clearing");
    expect(btn.textContent).toContain("Cache saaf ho raha hai");
    // Dusra click double-run nahi karega.
    fireEvent.click(btn);
    expect(clearBrowserCacheAndReload).toHaveBeenCalledTimes(1);
  });
  it("rail me bhi teddy button rehta hai, sirf logo", () => {
    mount({ collapsed: true });
    const btn = screen.getByLabelText("Cache clear + refresh");
    expect(btn.querySelector(".brand-logo")).not.toBeNull();
    expect(btn.textContent).not.toContain("ORA Dot");
  });
});
