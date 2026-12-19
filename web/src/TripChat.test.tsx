// @vitest-environment jsdom
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { ApiError } from "./api";
import type { ChatReply, TripVersion } from "./api";
import { TripChat } from "./TripChat";
import type { Itinerary, TravelerProfile } from "./types";

afterEach(cleanup);

const profile = { pace: 0.5 } as TravelerProfile;

function plan(score: number): Itinerary {
  return {
    trip_id: "trip-1",
    destination: { name: "Rome", lat: 0, lon: 0 },
    start_date: "2030-05-01",
    end_date: "2030-05-01",
    days: [],
    totals: { cost: 0, currency: "EUR", walking_minutes: 0 },
    score,
  };
}

const before = plan(1);
const after = plan(2);
const CHANGED: ChatReply = {
  status: "changed",
  message: "Day 2: removed Piazza Navona. Walking 27 → 20 min.",
  itinerary: after,
  profile,
  change_id: "c1",
};

// The chat inside a page that keeps the plan, like App does.
function renderChat(
  send: (tripId: string, message: string, earlier?: string) => Promise<ChatReply>,
  undo: () => Promise<TripVersion> = vi.fn(),
) {
  const onPlan = vi.fn();
  function Page() {
    const [itinerary, setItinerary] = useState(before);
    return (
      <>
        <TripChat
          itinerary={itinerary}
          onPlan={(version) => {
            onPlan(version);
            setItinerary(version.itinerary);
          }}
          send={send}
          undo={undo}
        />
        <button onClick={() => setItinerary(plan(3))}>Another change</button>
      </>
    );
  }
  render(<Page />);
  return onPlan;
}

function say(text: string) {
  fireEvent.change(screen.getByLabelText(/say one thing to change/i), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Change trip" }));
}

describe("TripChat", () => {
  it("sends the message and shows the new plan with what changed", async () => {
    const send = vi.fn(async () => CHANGED);
    const onPlan = renderChat(send);
    say("  day 2 is too tiring ");

    expect(await screen.findByText(CHANGED.message)).toBeTruthy();
    expect(send).toHaveBeenCalledWith("trip-1", "day 2 is too tiring", "");
    expect(onPlan).toHaveBeenCalledWith({ itinerary: after, profile });
    expect((screen.getByLabelText(/say one thing/i) as HTMLInputElement).value).toBe("");
  });

  it("undoes the change and puts the old plan back", async () => {
    const undo = vi.fn(async () => ({ itinerary: before, profile }));
    const onPlan = renderChat(async () => CHANGED, undo);
    say("day 2 is too tiring");
    fireEvent.click(await screen.findByRole("button", { name: "Undo this change" }));

    expect(await screen.findByText(/back to how it was/)).toBeTruthy();
    expect(undo).toHaveBeenCalledWith("trip-1", "c1");
    expect(onPlan).toHaveBeenLastCalledWith({ itinerary: before, profile });
    expect(screen.queryByRole("button", { name: "Undo this change" })).toBeNull();
  });

  it("takes Undo away once the trip is changed another way", async () => {
    renderChat(async () => CHANGED);
    say("day 2 is too tiring");
    await screen.findByRole("button", { name: "Undo this change" });
    fireEvent.click(screen.getByRole("button", { name: "Another change" }));

    expect(screen.queryByRole("button", { name: "Undo this change" })).toBeNull();
    expect(screen.queryByText(CHANGED.message)).toBeNull();
  });

  it("says why an undo is refused", async () => {
    renderChat(
      async () => CHANGED,
      async () => {
        throw new ApiError("The trip has changed since then.", 409);
      },
    );
    say("day 2 is too tiring");
    fireEvent.click(await screen.findByRole("button", { name: "Undo this change" }));
    expect((await screen.findByRole("alert")).textContent).toContain("changed since then");
  });

  it("keeps the plan and the text when nothing changed", async () => {
    const onPlan = renderChat(async () => ({ status: "unchanged", message: "I didn't understand that." }));
    say("sing me a song");

    expect(await screen.findByText("I didn't understand that.")).toBeTruthy();
    expect(onPlan).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Undo this change" })).toBeNull();
    expect((screen.getByLabelText(/say one thing/i) as HTMLInputElement).value).toBe("sing me a song");
  });

  it("sends the answer to a question together with the first message", async () => {
    const send = vi
      .fn<(tripId: string, message: string, earlier?: string) => Promise<ChatReply>>()
      .mockResolvedValueOnce({ status: "question", message: "What should it be?" })
      .mockResolvedValue(CHANGED);
    renderChat(send);
    say("less walking");
    await screen.findByText("What should it be?");
    expect((screen.getByLabelText(/say one thing/i) as HTMLInputElement).value).toBe("");

    say("10 minutes");
    await screen.findByText(CHANGED.message);
    expect(send).toHaveBeenLastCalledWith("trip-1", "10 minutes", "less walking");

    say("day 2 is too tiring"); // a new request starts clean
    await vi.waitFor(() => expect(send).toHaveBeenLastCalledWith("trip-1", "day 2 is too tiring", ""));
  });

  it.each([
    [503, "GROQ_API_KEY is not set", /isn't available right now/],
    [429, "Please wait a minute and try again.", /wait a minute/],
  ])("explains a %i error", async (status, detail, shown) => {
    renderChat(async () => {
      throw new ApiError(detail, status);
    });
    say("day 2 is too tiring");
    expect((await screen.findByRole("alert")).textContent).toMatch(shown);
  });

  it("asks for a message when the box is empty", () => {
    const send = vi.fn(async () => CHANGED);
    renderChat(send);
    say("   ");
    expect(screen.getByRole("alert").textContent).toMatch(/write what you'd like/i);
    expect(send).not.toHaveBeenCalled();
  });
});
