import type { Itinerary, PlanRequest, TravelerProfile } from "./types";

export const API_BASE = import.meta.env.VITE_API_BASE ?? "http://localhost:8000";

// An API error with a readable message. `field` is set when the problem is a form field
// the user can fix (today: an unknown or invalid destination), so the form can show the
// message on that field instead of only in a banner. `retryable` says whether sending the
// same request again may work: the server was unreachable (status 0), busy (429) or failed
// (5xx). A wrong date or an unknown city won't get better by retrying.
export class ApiError extends Error {
  readonly retryable: boolean;

  constructor(
    message: string,
    readonly status: number,
    readonly field?: "destination",
  ) {
    super(message);
    this.name = "ApiError";
    this.retryable = status === 0 || status === 429 || status >= 500;
  }
}

// Text from a crash or a network library ("HTTPSConnectionPool(host=...)", "[Errno 101]",
// "exhausted all attempts") means nothing to a traveler. It is replaced with a plain
// sentence; the original goes to the browser console for whoever is debugging.
const TECHNICAL = /ConnectionPool|Errno|Traceback|exhausted all attempts|Max retries|NewConnectionError|requests\.exceptions|timed out|Exception:/i;

const TRY_AGAIN_LATER = "Something went wrong on our side. Please try again in a minute.";

export function plainMessage(kind: string, status: number, message: string): string {
  if (!TECHNICAL.test(message)) return message;
  console.error(`${kind} request failed (${status}): ${message}`);
  // "Could not fetch 'Mara, Italy' from OpenStreetMap: ..." names the city it was loading.
  const city = /(?:fetch|look up) '([^']+)'/.exec(message)?.[1];
  if (city) {
    return `We couldn't load places for ${city} right now. Try again in a minute, or pick another city.`;
  }
  return TRY_AGAIN_LATER;
}

const UNREACHABLE =
  "Couldn't reach the Wanderwise server. It may be starting up (that can take a minute) or your connection dropped. Please try again.";

// fetch() itself throws when the server can't be reached at all ("Failed to fetch").
async function send(kind: string, url: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (err) {
    console.error(`${kind} request could not reach ${url}:`, err);
    throw new ApiError(UNREACHABLE, 0);
  }
}

// The backend returns errors as JSON like {"detail": {"destination_errors": [...]}}.
// Pull out the human-readable message instead of showing the raw body.
export function readableError(kind: string, status: number, detail: string): ApiError {
  const make = (message: string, field?: "destination") =>
    new ApiError(plainMessage(kind, status, message), status, field);
  try {
    const parsed = JSON.parse(detail) as { detail?: unknown };
    const inner = parsed.detail;
    if (typeof inner === "string" && inner) {
      return make(inner);
    }
    if (inner && typeof inner === "object") {
      const fields = inner as Record<string, unknown>;
      const messages: string[] = [];
      for (const value of Object.values(fields)) {
        if (Array.isArray(value) && value.length > 0) {
          messages.push(...value.map(String));
        }
      }
      if (messages.length > 0) {
        // A 422 with destination errors means the city itself is wrong ("'japan' is a
        // country, not a city"). A 503 uses the same key when OpenStreetMap is down, which
        // is not something the user can fix in the field.
        const destinationProblem =
          status === 422 && Array.isArray(fields.destination_errors) && fields.destination_errors.length > 0;
        return make(messages.join(" "), destinationProblem ? "destination" : undefined);
      }
      if (typeof fields.message === "string" && fields.message) {
        return make(fields.message);
      }
    }
  } catch {
    // Not JSON — fall through to the raw fallback below.
  }
  // Not the backend's JSON: a crash page or a proxy's error. Say what it means instead.
  if (status >= 500) {
    if (detail) console.error(`${kind} request failed (${status}): ${detail}`);
    return make(TRY_AGAIN_LATER);
  }
  if (!detail) {
    return make(`${kind} request failed (${status})`);
  }
  return make(`${kind} request failed (${status}): ${detail}`);
}

export async function postPlan(req: PlanRequest): Promise<Itinerary> {
  const resp = await send("Plan", `${API_BASE}/plan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  if (!resp.ok) {
    throw readableError("Plan", resp.status, await resp.text());
  }
  return (await resp.json()) as Itinerary;
}

export interface Feedback {
  accepted: string[];
  rejected: string[];
}

export async function postFeedback(
  tripId: string,
  feedback: Feedback,
): Promise<Itinerary> {
  const resp = await send(
    "Feedback",
    `${API_BASE}/trips/${encodeURIComponent(tripId)}/feedback`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(feedback),
    },
  );
  if (!resp.ok) {
    throw readableError("Feedback", resp.status, await resp.text());
  }
  return (await resp.json()) as Itinerary;
}

// A TravelerProfile the backend extracted from a free-text trip description, plus the
// names of the fields the traveler didn't mention (filled with the form's starting values),
// so the UI can ask them to double-check those.
export interface ProfileFromText {
  profile: TravelerProfile;
  defaults_used: string[];
}

export async function postProfileFromText(text: string): Promise<ProfileFromText> {
  const resp = await send("Profile", `${API_BASE}/profile/from-text`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!resp.ok) {
    throw readableError("Profile", resp.status, await resp.text());
  }
  return (await resp.json()) as ProfileFromText;
}

// A version of a trip: its plan and the settings it was made with.
export interface TripVersion {
  itinerary: Itinerary;
  profile: TravelerProfile;
}

// The answer to a chat message. The server writes `message` from what really changed.
export type ChatReply =
  | ({ status: "changed"; message: string; change_id: string } & TripVersion)
  // A question's answer is sent together with the message it is about (`earlier`).
  | { status: "unchanged" | "question"; message: string };

async function tripRequest<T>(kind: string, tripId: string, path: string, method: string, body?: object): Promise<T> {
  const resp = await send(kind, `${API_BASE}/trips/${encodeURIComponent(tripId)}${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!resp.ok) throw readableError(kind, resp.status, await resp.text());
  return (await resp.json()) as T;
}

export function postChat(tripId: string, message: string, earlier = ""): Promise<ChatReply> {
  return tripRequest("Chat", tripId, "/chat", "POST", { message, earlier });
}

// Back to the exact version before a chat change.
export function postUndo(tripId: string, changeId: string): Promise<TripVersion> {
  return tripRequest("Undo", tripId, "/undo", "POST", { change_id: changeId });
}

// Let a day that was kept light fill up again.
export function clearDayLimit(tripId: string, date: string): Promise<Itinerary> {
  return tripRequest("Day limit", tripId, `/days/${encodeURIComponent(date)}/limit`, "DELETE");
}

// A saved trip's latest plan (the backend keeps every planned trip, re-plans included).
export async function getTrip(tripId: string): Promise<Itinerary> {
  const resp = await send("Trip", `${API_BASE}/trips/${encodeURIComponent(tripId)}`);
  if (!resp.ok) {
    if (resp.status === 404) {
      throw new ApiError("This trip couldn't be found. It may have been deleted from the planner.", 404);
    }
    throw readableError("Trip", resp.status, await resp.text());
  }
  return (await resp.json()) as Itinerary;
}

// A place the traveler could add, or use instead of a stop (GET /trips/{id}/suggestions).
export interface Suggestion {
  place_id: string;
  name: string;
  reason: string;
  cost?: number;
  cost_confidence?: "known" | "inferred" | "unknown";
}

// The backend doesn't have the suggestions endpoint yet; the UI says so instead of failing.
export class SuggestionsUnavailable extends Error {
  constructor() {
    super("Adding and swapping places isn't available yet.");
    this.name = "SuggestionsUnavailable";
  }
}

export async function getSuggestions(
  tripId: string,
  options: { replace?: string; date?: string } = {},
): Promise<Suggestion[]> {
  const params = new URLSearchParams();
  if (options.replace) params.set("replace", options.replace);
  if (options.date) params.set("date", options.date);
  const query = params.toString();
  const resp = await send(
    "Suggestions",
    `${API_BASE}/trips/${encodeURIComponent(tripId)}/suggestions${query ? `?${query}` : ""}`,
  );
  if (resp.status === 404 || resp.status === 405 || resp.status === 501) {
    // A 404 that names the trip means the trip is gone; any other 404 means no endpoint.
    const text = await resp.text();
    if (resp.status === 404 && /No trip with id/.test(text)) throw readableError("Suggestions", 404, text);
    throw new SuggestionsUnavailable();
  }
  if (!resp.ok) throw readableError("Suggestions", resp.status, await resp.text());
  const body = (await resp.json()) as { suggestions?: Suggestion[] };
  return body.suggestions ?? [];
}
