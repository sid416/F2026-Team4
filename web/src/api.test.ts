import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, getTrip, postPlan, readableError } from "./api";
import type { PlanRequest } from "./types";

function detail(body: unknown): string {
  return JSON.stringify({ detail: body });
}

describe("readableError", () => {
  it("shows destination errors", () => {
    const err = readableError("Plan", 422, detail({ destination_errors: ["'japan' is a country, not a city"] }));
    expect(err.message).toBe("'japan' is a country, not a city");
  });

  it("shows request and profile errors too", () => {
    const err = readableError(
      "Plan",
      422,
      detail({ request_errors: ["End date is before start date."], profile_errors: ["Pace must be 0 to 1."] }),
    );
    expect(err.message).toBe("End date is before start date. Pace must be 0 to 1.");
  });

  it("shows a plain string detail", () => {
    expect(readableError("Plan", 503, detail("OpenStreetMap is unreachable")).message).toBe(
      "OpenStreetMap is unreachable",
    );
  });

  it("falls back to the status when a non-server error has an empty body", () => {
    expect(readableError("Plan", 400, "").message).toBe("Plan request failed (400)");
  });

  it("turns a server failure without a readable body into a plain sentence", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    expect(readableError("Plan", 500, "").message).toBe(
      "Something went wrong on our side. Please try again in a minute.",
    );
    expect(readableError("Plan", 502, "<html>Bad Gateway</html>").message).toBe(
      "Something went wrong on our side. Please try again in a minute.",
    );
  });

  it("marks a 422 destination error as fixable in the Destination field", () => {
    const err = readableError("Plan", 422, detail({ destination_errors: ["'japan' is a country, not a city"] }));
    expect(err.field).toBe("destination");
  });

  it("does not blame the field when OpenStreetMap is unreachable (503)", () => {
    const err = readableError("Plan", 503, detail({ destination_errors: ["OpenStreetMap is unreachable"] }));
    expect(err.field).toBeUndefined();
    expect(err.message).toBe("OpenStreetMap is unreachable");
  });
});

describe("technical error text", () => {
  afterEach(() => vi.restoreAllMocks());

  it("never reaches the traveler: the city fetch failure on the live site", () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const raw =
      "Could not fetch 'Mara, Italy' from OpenStreetMap: [combined] exhausted all attempts: " +
      "HTTPSConnectionPool(host='overpass-api.de', port=443): Max retries exceeded with url: " +
      "/api/interpreter (Caused by NewConnectionError(... [Errno 101] Network is unreachable))";
    const err = readableError("Plan", 503, detail({ destination_errors: [raw] }));
    expect(err.message).toBe(
      "We couldn't load places for Mara, Italy right now. Try again in a minute, or pick another city.",
    );
    expect(err.message).not.toMatch(/Errno|HTTPSConnectionPool|overpass/);
    expect(logged).toHaveBeenCalled(); // the details stay available for debugging
  });

  it("without a city name becomes a general sentence", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const err = readableError("Plan", 500, detail("Traceback (most recent call last): KeyError 'x'"));
    expect(err.message).toBe("Something went wrong on our side. Please try again in a minute.");
  });

  it("leaves messages written for people alone", () => {
    expect(readableError("Plan", 422, detail({ destination_errors: ["'japan' is a country, not a city"] })).message).toBe(
      "'japan' is a country, not a city",
    );
  });
});

describe("retrying", () => {
  it("is offered when the server failed, was busy or could not be reached", () => {
    expect(new ApiError("x", 503).retryable).toBe(true);
    expect(new ApiError("x", 500).retryable).toBe(true);
    expect(new ApiError("x", 429).retryable).toBe(true);
    expect(new ApiError("x", 0).retryable).toBe(true);
  });

  it("is not offered when the request itself is wrong", () => {
    expect(new ApiError("x", 422, "destination").retryable).toBe(false);
    expect(new ApiError("x", 404).retryable).toBe(false);
    expect(new ApiError("x", 400).retryable).toBe(false);
  });
});

describe("an unreachable server", () => {
  afterEach(() => vi.restoreAllMocks());

  it("gives a plain, retryable error instead of 'Failed to fetch'", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
    const err = await postPlan({} as PlanRequest).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(0);
    expect((err as ApiError).retryable).toBe(true);
    expect((err as ApiError).message).toMatch(/^Couldn't reach the Wanderwise server/);
    await expect(getTrip("abc")).rejects.toThrow(/Couldn't reach the Wanderwise server/);
  });
});
