// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { PlanError } from "./PlanError";

afterEach(cleanup);

describe("PlanError", () => {
  it("offers Try again when retrying may help, and calls it", () => {
    const retry = vi.fn();
    render(<PlanError message="Could not plan the trip." planStillShown={false} onRetry={retry} />);
    expect(screen.getByRole("alert").textContent).toContain("Could not plan the trip.");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("has no button when retrying would not help", () => {
    render(<PlanError message="Pick a city, not a country." planStillShown={false} />);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says when the previous plan is still shown", () => {
    render(<PlanError message="Could not plan the trip." planStillShown onRetry={() => {}} />);
    expect(screen.getByRole("alert").textContent).toContain("Your current plan is still below.");
  });
});
