// Triggers pane tests (Phase 2 — Dot Automations).
//
// The pane is pure UI over callbacks: kind filtering, the email /
// webhook forms, the calendar strip and Undo are all asserted
// through the props the parent passes in. The server behaviour
// (validation, secret hashing, Gmail dedup) is covered by
// tests/test_triggers.py.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ScheduledTasksPane from "./ScheduledTasksPane";
import type { ScheduledTask, TriggerEvent } from "../api/client";

// No global setup file unmounts between tests — each render in this
// file must clean up after itself, or later tests see earlier rows.
afterEach(() => cleanup());

const BASE_TASK: ScheduledTask = {
  id: 1,
  name: "Morning inbox",
  instruction: "Summarise my inbox",
  schedule_kind: "cron",
  schedule_value: "0 9 * * 1-5",
  task_type: "task",
  enabled: true,
  created_at: "2026-12-10T00:00:00Z",
  updated_at: "2026-12-10T00:00:00Z",
  last_run_at: null,
  last_status: null,
  last_detail: "",
  trigger_kind: "schedule",
  bot_id: "main",
  event_match: {},
  has_webhook_secret: false,
  next_run_at: "2026-12-11T09:00:00-05:00",
};

const EMAIL_TASK: ScheduledTask = {
  ...BASE_TASK,
  id: 2,
  name: "Acme invoices",
  instruction: "Draft a reply",
  schedule_kind: "interval",
  schedule_value: "15",
  trigger_kind: "gmail",
  event_match: { from_contains: "acme@example.com" },
  next_run_at: null,
};

const HOOK_TASK: ScheduledTask = {
  ...BASE_TASK,
  id: 3,
  name: "Acme orders",
  instruction: "Summarise the order",
  schedule_kind: "interval",
  schedule_value: "15",
  trigger_kind: "webhook",
  event_match: { path: "acme-order" },
  has_webhook_secret: true,
  next_run_at: null,
};

function renderPane(
  props: Partial<Parameters<typeof ScheduledTasksPane>[0]> = {},
) {
  return render(
    <ScheduledTasksPane
      tasks={[BASE_TASK, EMAIL_TASK, HOOK_TASK]}
      loading={false}
      loadError=""
      onRetryTasks={vi.fn()}
      onCreate={vi.fn()}
      onToggle={vi.fn()}
      onDelete={vi.fn()}
      onRunNow={vi.fn()}
      onUndo={vi.fn()}
      {...props}
    />,
  );
}

describe("Triggers pane", () => {
  it("lists all three trigger kinds with their trigger line", () => {
    renderPane();
    expect(screen.getByText("Morning inbox")).toBeTruthy();
    expect(screen.getByText("Acme invoices")).toBeTruthy();
    expect(screen.getByText("Acme orders")).toBeTruthy();
    expect(
      screen.getByText(/When an email from acme@example\.com arrives/),
    ).toBeTruthy();
    expect(
      screen.getByText(/When a webhook to \/acme-order arrives/),
    ).toBeTruthy();
  });

  it("filters by kind", () => {
    renderPane();
    fireEvent.click(screen.getByRole("button", { name: "Email" }));
    expect(screen.queryByText("Morning inbox")).toBeNull();
    expect(screen.getByText("Acme invoices")).toBeTruthy();
    expect(screen.queryByText("Acme orders")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Webhook" }));
    expect(screen.getByText("Acme orders")).toBeTruthy();
    expect(screen.queryByText("Acme invoices")).toBeNull();
  });

  it("shows the calendar strip for time triggers only", () => {
    // next_run_at is tomorrow, whenever the test runs.
    const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000);
    const timed: ScheduledTask = {
      ...BASE_TASK,
      next_run_at: tomorrow.toISOString(),
    };
    renderPane({ tasks: [timed, EMAIL_TASK, HOOK_TASK] });
    expect(screen.getByText("This week")).toBeTruthy();
    // The name appears twice: once in the calendar item, once in
    // the trigger card below.
    expect(screen.getAllByText(/Morning inbox/).length).toBe(2);
    const calendar = screen.getByText("This week").parentElement;
    expect(calendar?.textContent).toContain("Morning inbox");
    // Event triggers have no next time — they never appear here.
    expect(calendar?.textContent).not.toContain("Acme invoices");
    expect(calendar?.textContent).not.toContain("Acme orders");
  });

  it("creates an email trigger from the form", () => {
    const onCreate = vi.fn();
    renderPane({ onCreate });
    fireEvent.change(
      screen.getByLabelText("Email trigger name"),
      { target: { value: "New mail" } },
    );
    fireEvent.change(screen.getByLabelText("Email trigger job"), {
      target: { value: "Summarise it" },
    });
    fireEvent.change(screen.getByLabelText("Email sender to match"), {
      target: { value: "boss@example.com" },
    });
    fireEvent.click(
      screen.getByRole("button", {
        name: /Add email trigger/,
      }),
    );
    expect(onCreate).toHaveBeenCalledWith(
      "New mail",
      "Summarise it",
      "interval",
      "15",
      {
        trigger_kind: "gmail",
        event_match: { from_contains: "boss@example.com" },
      },
    );
  });

  it("creates a webhook trigger from the form", () => {
    const onCreate = vi.fn();
    renderPane({ onCreate });
    fireEvent.change(screen.getByLabelText("Webhook trigger name"), {
      target: { value: "Orders" },
    });
    fireEvent.change(screen.getByLabelText("Webhook trigger job"), {
      target: { value: "Summarise it" },
    });
    fireEvent.change(screen.getByLabelText("Webhook path"), {
      target: { value: "shop-orders" },
    });
    fireEvent.click(
      screen.getByRole("button", {
        name: /Add webhook trigger/,
      }),
    );
    expect(onCreate).toHaveBeenCalledWith(
      "Orders",
      "Summarise it",
      "interval",
      "15",
      {
        trigger_kind: "webhook",
        event_match: { path: "shop-orders" },
      },
    );
  });

  it("shows a webhook secret once, with the hook URL", () => {
    renderPane({
      webhookSecret: {
        taskName: "Acme orders",
        path: "acme-order",
        secret: "sekrit-shown-once",
      },
    });
    expect(
      screen.getByText(/Webhook secret for Acme orders/),
    ).toBeTruthy();
    expect(screen.getByText(/sekrit-shown-once/)).toBeTruthy();
    // The hook URL appears twice: once in the secret box, once in
    // the webhook trigger's own card.
    expect(screen.getAllByText(/\/api\/hooks\/acme-order/).length).toBe(
      2,
    );
  });

  it("shows run history under the trigger and calls Undo", () => {
    const onUndo = vi.fn();
    const events: TriggerEvent[] = [
      {
        id: 1,
        trigger_id: 2,
        source: "gmail",
        external_id: "m1",
        detail: "alex@example.com — Invoice 42",
        seen_at: "2026-12-10T09:00:00-05:00",
        run_status: "ok",
      },
    ];
    renderPane({ events, onUndo });
    expect(screen.getByText(/Invoice 42/)).toBeTruthy();
    const undoButtons = screen.getAllByRole("button", {
      name: "Undo last run",
    });
    fireEvent.click(undoButtons[0]);
    expect(onUndo).toHaveBeenCalledWith(1);
  });

  it("shows the empty state when there are no triggers", () => {
    renderPane({ tasks: [] });
    expect(screen.getByText("No triggers yet.")).toBeTruthy();
  });
});
