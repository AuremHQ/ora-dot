import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import ConnectionPill from "./ConnectionPill";
import {
  resetConnectionForTests,
  setConnectionStatus,
} from "../api/connection";

describe("ConnectionPill", () => {
  beforeEach(() => resetConnectionForTests());

  it("online par kuch nahi dikhta, offline/reconnecting par Hinglish pill", () => {
    render(<ConnectionPill />);
    expect(screen.queryByRole("status")).toBeNull();
    act(() => setConnectionStatus("offline"));
    expect(screen.getByText("Dot se connection nahi hai")).toBeTruthy();
    act(() => setConnectionStatus("reconnecting"));
    expect(screen.getByText("Dobara jud raha hai…")).toBeTruthy();
    act(() => setConnectionStatus("online"));
    expect(screen.queryByRole("status")).toBeNull();
  });
});
