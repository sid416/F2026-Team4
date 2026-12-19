// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

import { ItineraryView } from "./ItineraryView";
import type { Itinerary, PlanRequest } from "./types";

afterEach(cleanup);

const itinerary: Itinerary = {
  trip_id: "trip-1",
  destination: { name: "Tokyo", lat: 35.6, lon: 139.7 },
  start_date: "2030-05-01",
  end_date: "2030-05-01",
  days: [
    {
      date: "2030-05-01",
      items: [
        {
          place_id: "p1",
          name: "Sensō-ji",
          start: "09:30",
          end: "11:00",
          cost: 0,
          description: "Sensō-ji is an ancient Buddhist temple in Asakusa, Tokyo.",
          description_source: "wikipedia",
          open_hours: [["06:00", "17:00"]],
          reason: "History.",
          confidence: "known",
        },
        {
          place_id: "p2",
          name: "Tsukiji Outer Market",
          start: "11:30",
          end: "12:30",
          cost: 3000,
          reason: "Food.",
          confidence: "inferred",
          travel_from_prev: { minutes: 25, mode: "walk" },
        },
      ],
    },
  ],
  totals: { cost: 14000, currency: "JPY", walking_minutes: 25 },
  score: 0.78,
};

function request(budget: { total: number; currency: string }): PlanRequest {
  return {
    destination: { name: "Tokyo, Japan" },
    start_date: "2030-05-01",
    end_date: "2030-05-01",
    profile: {
      interests: {},
      pace: 0.5,
      max_walk_minutes: 20,
      day_start: "09:30",
      day_end: "22:00",
      budget,
      dietary: [],
      accessibility: [],
      avoid: [],
      novelty_appetite: 0.3,
      feedback: { accepted: [], rejected: [] },
    },
  };
}

function renderPlan(req: PlanRequest | null, extra: Partial<Parameters<typeof ItineraryView>[0]> = {}) {
  render(
    <ItineraryView
      itinerary={itinerary}
      request={req}
      rejected={[]}
      onToggleReject={() => {}}
      onReplan={() => {}}
      replanning={false}
      lastRemoved={null}
      onUndo={() => {}}
      undoing={false}
      {...extra}
    />,
  );
}

describe("ItineraryView", () => {
  it("compares the total with the traveler's budget", () => {
    renderPlan(request({ total: 120000, currency: "JPY" }));
    expect(screen.getByText(/of your ¥120,000 budget/)).toBeTruthy();
  });

  it("says when the plan goes over budget", () => {
    renderPlan(request({ total: 10000, currency: "JPY" }));
    expect(screen.getByText(/¥4,000 over your ¥10,000 budget/)).toBeTruthy();
  });

  it("says when the budget could not be applied because of the currency", () => {
    renderPlan(request({ total: 1200, currency: "EUR" }));
    expect(screen.getByText(/Budget in EUR not applied: prices here are in JPY/)).toBeTruthy();
  });

  it("shows a day's stop limit, with a way to clear it", () => {
    const light = { ...itinerary, days: [{ ...itinerary.days[0], max_stops: 4 }] };
    const onClearLimit = vi.fn(async () => {});
    renderPlan(null, { itinerary: light, onClearLimit });

    expect(screen.getByText(/Day 1 kept light, 4 stops max/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop keeping Day 1 light" }));
    expect(onClearLimit).toHaveBeenCalledWith("2030-05-01");
  });

  it("shows the limit but no Clear button on a shared trip", () => {
    const light = { ...itinerary, days: [{ ...itinerary.days[0], max_stops: 4 }] };
    renderPlan(null, { itinerary: light, readOnly: true, onClearLimit: vi.fn() });
    expect(screen.getByText(/4 stops max/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Stop keeping/ })).toBeNull();
  });

  it("labels every stop's opening-hours confidence, including verified ones", () => {
    renderPlan(null);
    const stops = within(screen.getByRole("region", { name: /Day 1/ }));
    expect(stops.getByText("Hours verified")).toBeTruthy();
    expect(stops.getByText("Hours estimated")).toBeTruthy();
  });

  it("says how far a walk goes over the traveler's limit, and flags that walk", () => {
    renderPlan(request({ total: 120000, currency: "JPY" }));
    expect(screen.getByText("5 min over your 20-min limit · 25 min walking in total")).toBeTruthy();
    expect(screen.getByText(/25 min walk from the previous stop, 5 min over your 20-min limit/)).toBeTruthy();
  });

  it("shows each stop's time as AM and PM", () => {
    renderPlan(null);
    expect(screen.getByText("9:30 AM - 11:00 AM")).toBeTruthy();
  });

  it("says when each place opens and closes", () => {
    renderPlan(null);
    expect(screen.getByText("Open 6:00 AM – 5:00 PM")).toBeTruthy();
  });

  it("shows Tickets, not a second Website link, for a paid attraction", () => {
    const paid = structuredClone(itinerary);
    paid.days[0].items[1].website = "https://www.tsukiji.or.jp";
    paid.days[0].items[1].reason = "Matches your interest in history.";
    renderPlan(null, { itinerary: paid });
    expect(screen.queryByRole("link", { name: "Website of Tsukiji Outer Market" })).toBeNull();
    expect(screen.getByRole("link", { name: /Tickets for Tsukiji Outer Market/ })).toBeTruthy();
  });

  it("links to a place's own website", () => {
    const withSite = structuredClone(itinerary);
    withSite.days[0].items[0].website = "https://www.senso-ji.jp";
    renderPlan(null, { itinerary: withSite });

    const site = screen.getByRole("link", { name: "Website of Sensō-ji" });
    expect(site.getAttribute("href")).toBe("https://www.senso-ji.jp");
    expect(site.getAttribute("target")).toBe("_blank");
  });

  it("says what each place is, crediting Wikipedia", () => {
    renderPlan(null);
    expect(screen.getByText(/Sensō-ji is an ancient Buddhist temple in Asakusa, Tokyo\./)).toBeTruthy();
    expect(screen.getByText("(Wikipedia)")).toBeTruthy();
  });

  it("shows the day's weather when there is a forecast", () => {
    const rainy = structuredClone(itinerary);
    rainy.days[0].weather = { summary: "Rain likely", rainy: true, rain_probability: 85, temp_min_c: 11, temp_max_c: 15 };
    renderPlan(null, { itinerary: rainy });
    expect(screen.getByText("Rain likely · 85% · 11–15 °C")).toBeTruthy();
  });

  it("shows each day's stops, walking and cost", () => {
    renderPlan(null);
    expect(screen.getByText("2 stops · 25 min walking · ¥3,000")).toBeTruthy();
  });

  it("shows a failed re-plan next to the Re-plan button", () => {
    renderPlan(null, { rejected: ["p1"], replanError: "Couldn't re-plan the trip: Planner is restarting. Your plan hasn't changed." });
    expect(screen.getByRole("alert").textContent).toContain("Couldn't re-plan the trip");
    expect(screen.getByRole("button", { name: "Re-plan trip" })).toBeTruthy();
  });

  it("offers Undo after a re-plan removed places", () => {
    const onUndo = vi.fn();
    renderPlan(null, { lastRemoved: [{ id: "p9", name: "Harajuku" }], onUndo });
    expect(screen.getByRole("status").textContent).toContain("Removed Harajuku and re-planned the trip.");
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledTimes(1);
  });

  it("shows each stop's time in 12-hour format with a hyphen", () => {
    renderPlan(null);
    expect(screen.getByText("9:30 AM - 11:00 AM")).toBeTruthy();
    expect(screen.getByText("11:30 AM - 12:30 PM")).toBeTruthy();
  });

  it("shows the matched interest next to each place", () => {
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        days: [{ ...itinerary.days[0], items: [{ ...itinerary.days[0].items[0], reason: "Matches your interest in history." }] }],
      },
    });
    expect(screen.getByText("Matches your interest: history")).toBeTruthy();
  });

  it("lists why each stop is in the plan, in the scheduler's order", () => {
    const reasons = ["Open until 7:30 PM", "7 min walk", "Within budget", "Fits your interest: history"];
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        days: [{ ...itinerary.days[0], items: [{ ...itinerary.days[0].items[0], reasons }] }],
      },
    });
    const list = screen.getByRole("list", { name: "Why Sensō-ji is in the plan" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(reasons);
  });

  it("shows no reasons for a trip saved before stops had them", () => {
    renderPlan(null);
    expect(screen.queryByRole("list", { name: /is in the plan/ })).toBeNull();
  });

  it("does not label unverified opening hours", () => {
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        days: [{ ...itinerary.days[0], items: [{ ...itinerary.days[0].items[0], confidence: "unknown" }] }],
      },
    });
    expect(screen.queryByText(/Hours unverified/)).toBeNull();
  });

  it("shows a place's description when the data has one", () => {
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        days: [{ ...itinerary.days[0], items: [{ ...itinerary.days[0].items[0], description: "Tokyo's oldest temple." }] }],
      },
    });
    expect(screen.getByText("Tokyo's oldest temple.")).toBeTruthy();
  });

  it("names the places whose opening hours aren't listed, instead of a bare count", () => {
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        warnings: ["Opening hours are unverified for 1 scheduled place(s).", "Some travel times are estimates."],
        days: [{ ...itinerary.days[0], items: [{ ...itinerary.days[0].items[0], confidence: "unknown" }] }],
      },
    });
    const notes = within(screen.getByRole("list", { name: "Things to know about this plan" }));
    expect(notes.getByText("Opening hours aren't listed for Sensō-ji (Day 1). Check before you go.")).toBeTruthy();
    expect(notes.queryByText(/unverified for 1 scheduled place/)).toBeNull();
    expect(notes.getByText("Some travel times are estimates.")).toBeTruthy();
  });

  it("keeps the optimizer's warnings as they are when every stop has hours", () => {
    renderPlan(null, { itinerary: { ...itinerary, warnings: ["Costs are unverified for 1 scheduled place(s)."] } });
    expect(screen.getByText("Costs are unverified for 1 scheduled place(s).")).toBeTruthy();
  });

  it("links every stop to Google Maps, and paid attractions with a website to tickets", () => {
    renderPlan(null, {
      itinerary: {
        ...itinerary,
        days: [
          {
            ...itinerary.days[0],
            items: [
              { ...itinerary.days[0].items[0], cost: 18, website: "https://example.org/tickets" },
              { ...itinerary.days[0].items[1], reason: "Matches your interest in food.", website: "https://example.org/menu" },
            ],
          },
        ],
      },
    });
    // The name starts with the visible word "Map", so voice control and Lighthouse match it.
    const maps = screen.getAllByRole("link", { name: /^Map: .+ \(opens Google Maps in a new tab\)$/ });
    expect(maps).toHaveLength(2);
    expect(maps[0].getAttribute("href")).toContain("google.com/maps/search");
    const tickets = screen.getAllByRole("link", { name: /^Tickets for/ });
    expect(tickets).toHaveLength(1);
    expect(tickets[0].getAttribute("href")).toBe("https://example.org/tickets");
    expect(screen.getByRole("link", { name: /Day route in Google Maps/ })).toBeTruthy();
  });

  it("offers calendar and PDF export", () => {
    renderPlan(null);
    const exportGroup = within(screen.getByRole("group", { name: "Save or export this plan" }));
    expect(exportGroup.getByRole("button", { name: "Add to calendar" })).toBeTruthy();
    expect(exportGroup.getByRole("button", { name: "Save as PDF" })).toBeTruthy();
  });

  it("ends the walking scale bar at the limit tick when the plan is within the limit", () => {
    const { container } = render(
      <ItineraryView
        itinerary={{
          ...itinerary,
          days: [{ ...itinerary.days[0], items: [itinerary.days[0].items[0], { ...itinerary.days[0].items[1], travel_from_prev: { minutes: 20, mode: "walk" } }] }],
        }}
        request={request({ total: 120000, currency: "JPY" })}
        rejected={[]}
        onToggleReject={() => {}}
        onReplan={() => {}}
        replanning={false}
        lastRemoved={null}
        onUndo={() => {}}
        undoing={false}
      />,
    );
    const tick = container.querySelector<HTMLElement>(".scale-tick");
    expect(parseFloat(tick?.style.left ?? "")).toBe(100);
  });
  it("offers Save trip, and says when the trip is saved", () => {
    const onSave = vi.fn();
    renderPlan(null, { save: { status: "unsaved", onSave } });
    fireEvent.click(screen.getByRole("button", { name: "Save trip" }));
    expect(onSave).toHaveBeenCalledTimes(1);
    cleanup();
    renderPlan(null, { save: { status: "saved", onSave } });
    expect(screen.getByText("Saved to My trips")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save trip" })).toBeNull();
  });
});
