// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

import type { ChatReply } from "./api";
import { App } from "./App";
import type { Itinerary, PlanRequest, TravelerProfile } from "./types";

const { answers } = vi.hoisted(() => ({ answers: [] as ((reply: unknown) => void)[] }));

function request(city: string): PlanRequest {
  const profile = {
    pace: 0.5,
    max_walk_minutes: 20,
    day_start: "09:00",
    day_end: "20:00",
    budget: { total: 1000, currency: "EUR" },
  } as TravelerProfile;
  return { profile, destination: { name: city }, start_date: "2030-05-01", end_date: "2030-05-01" } as PlanRequest;
}

function plan(city: string): Itinerary {
  return {
    trip_id: city,
    destination: { name: city, lat: 0, lon: 0 },
    start_date: "2030-05-01",
    end_date: "2030-05-01",
    days: [],
    totals: { cost: 0, currency: "EUR", walking_minutes: 0 },
    score: 1,
  };
}

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  postPlan: async (req: PlanRequest) => plan(req.destination.name),
  postChat: () => new Promise((resolve) => answers.push(resolve)),
}));

// The form only has to plan a trip and show the settings the chat gave it.
vi.mock("./PreferenceForm", () => ({
  PreferenceForm: (props: { onSubmit: (r: PlanRequest) => void; changedProfile?: TravelerProfile | null }) => (
    <>
      <button onClick={() => props.onSubmit(request("Rome"))}>Plan Rome</button>
      <button onClick={() => props.onSubmit(request("Paris"))}>Plan Paris</button>
      <output>budget from chat: {props.changedProfile?.budget.total ?? "none"}</output>
    </>
  ),
}));
vi.mock("./ItineraryView", () => ({
  ItineraryView: (props: { itinerary: Itinerary; request: PlanRequest | null }) => (
    <p>
      {props.itinerary.trip_id} with {props.request?.profile.budget.total}
    </p>
  ),
}));

afterEach(() => {
  cleanup();
  answers.length = 0;
});

const CHEAPER: ChatReply = {
  status: "changed",
  message: "Budget 1,000 EUR → 600 EUR.",
  itinerary: plan("Rome"),
  profile: { ...request("Rome").profile, budget: { total: 600, currency: "EUR" } },
  change_id: "c1",
};

async function askForALowerBudget() {
  render(<App />);
  fireEvent.click(await screen.findByText("Plan Rome"));
  await screen.findByText("Rome with 1000");
  fireEvent.change(screen.getByLabelText(/say one thing to change/i), { target: { value: "budget 600" } });
  fireEvent.click(screen.getByRole("button", { name: "Change trip" }));
}

describe("App and the trip chat", () => {
  it("shows the settings the chat changed", async () => {
    await askForALowerBudget();
    await act(async () => answers[0](CHEAPER));
    expect(screen.getByText("Rome with 600")).toBeTruthy();
    expect(screen.getByText("budget from chat: 600")).toBeTruthy();
  });

  it("leaves another trip alone when the answer comes late", async () => {
    await askForALowerBudget();
    fireEvent.click(screen.getByText("Plan Paris"));
    await screen.findByText("Paris with 1000");
    await act(async () => answers[0](CHEAPER));
    expect(screen.getByText("Paris with 1000")).toBeTruthy();
    expect(screen.getByText("budget from chat: none")).toBeTruthy();
  });
});
