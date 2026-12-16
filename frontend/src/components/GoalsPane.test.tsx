import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const list = vi.fn();
const stop = vi.fn();
const answer = vi.fn();
const resume = vi.fn();
const startWebsite = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    goals: {
      list: (...a: unknown[]) => list(...a),
      stop: (...a: unknown[]) => stop(...a),
      answer: (...a: unknown[]) => answer(...a),
      resume: (...a: unknown[]) => resume(...a),
      startWebsite: (...a: unknown[]) => startWebsite(...a),
      startCustomers: vi.fn(),
      startAds: vi.fn(),
    },
  },
}));
import GoalsPane from "./GoalsPane";

const g = (over: Record<string, unknown> = {}) => ({
  goal_id: "site-1", title: "My site", status: "done", current_step: 3,
  steps_total: 3, budget: { max_steps: 20, max_minutes: 30 },
  budget_used: { steps: 4, minutes: 1.5 }, paused_reason: "", question: "",
  fail_reason: "", active: false, interrupted: false, updated_at: "", ...over,
});
beforeEach(() => {
  [list, stop, answer, resume, startWebsite].forEach((m) => m.mockReset());
  stop.mockResolvedValue({ ok: true });
  answer.mockResolvedValue({ ok: true });
  resume.mockResolvedValue({ ok: true });
  startWebsite.mockResolvedValue({ ok: true });
});
afterEach(cleanup);

describe("GoalsPane", () => {
  it("shows loading, then the empty state", async () => {
    list.mockResolvedValue({ goals: [] });
    render(<GoalsPane />);
    expect(screen.getByText(/Loading goals/)).toBeTruthy();
    await screen.findByText(/No goals yet/);
  });
  it("shows an error with Retry", async () => {
    list.mockRejectedValueOnce(new Error("boom")).mockResolvedValue({ goals: [] });
    render(<GoalsPane />);
    await screen.findByText(/Could not load goals/);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText(/No goals yet/);
  });
  it("lists recent goals", async () => {
    list.mockResolvedValue({ goals: [g(), g({ goal_id: "x", title: "Other" })] });
    render(<GoalsPane />);
    await waitFor(() => expect(screen.getAllByTestId("goal-row").length).toBe(2));
  });
  it("active goal: question, answer, Stop; hides start form", async () => {
    list.mockResolvedValue({ goals: [g({ active: true, status: "paused", question: "Which colour?" })] });
    render(<GoalsPane />);
    await screen.findByText("Which colour?");
    expect(screen.getByText(/One goal runs at a time/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Your answer"), { target: { value: "blue" } });
    fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await waitFor(() => expect(answer).toHaveBeenCalledWith("blue"));
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stop).toHaveBeenCalled());
  });
  it("interrupted goal offers Resume", async () => {
    list.mockResolvedValue({ goals: [g({ status: "running", interrupted: true })] });
    render(<GoalsPane />);
    fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(resume).toHaveBeenCalledWith("site-1"));
  });
  it("start needs a brief and folder; then calls the API", async () => {
    list.mockResolvedValue({ goals: [] });
    render(<GoalsPane />);
    await screen.findByText(/No goals yet/);
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.getByText(/Write what you want first/)).toBeTruthy();
    expect(startWebsite).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/What do you want/), { target: { value: "a cafe site" } });
    fireEvent.change(screen.getByLabelText(/Folder/), { target: { value: "cafe" } });
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await waitFor(() => expect(startWebsite).toHaveBeenCalled());
    expect(startWebsite.mock.calls[0][0].site_dir).toBe("cafe");
  });
  it("a refused start shows the server's reason", async () => {
    list.mockResolvedValue({ goals: [] });
    startWebsite.mockResolvedValue({ ok: false, error: "folder outside work dir" });
    render(<GoalsPane />);
    await screen.findByText(/No goals yet/);
    fireEvent.change(screen.getByLabelText(/What do you want/), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText(/Folder/), { target: { value: "../evil" } });
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await screen.findByText(/folder outside work dir/);
  });
});
