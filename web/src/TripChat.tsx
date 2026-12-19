import { useState } from "react";
import type { FormEvent } from "react";

import { ApiError, postChat, postUndo } from "./api";
import type { ChatReply, TripVersion } from "./api";
import type { Itinerary } from "./types";

interface Props {
  // The plan on screen. Undo is offered only while it is still the one the chat made.
  itinerary: Itinerary;
  onPlan: (version: TripVersion) => void;
  send?: (tripId: string, message: string, earlier?: string) => Promise<ChatReply>;
  undo?: (tripId: string, changeId: string) => Promise<TripVersion>;
}

const MAX_MESSAGE = 300;

type Result =
  | { kind: "changed"; text: string; changeId: string; plan: Itinerary }
  | { kind: "info"; text: string }
  | { kind: "error"; text: string };

function messageFor(err: unknown): string {
  if (err instanceof ApiError && err.status === 503) {
    return "The trip assistant isn't available right now. You can still change the trip with the buttons on each stop.";
  }
  return err instanceof Error ? err.message : "Something went wrong. Nothing changed.";
}

// "Change this trip": the traveler writes what they want, the server makes one change and says
// what really changed. Undo puts back the version from before.
export function TripChat({ itinerary, onPlan, send = postChat, undo = postUndo }: Props) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState<"send" | "undo" | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  // What the traveler wrote before the assistant asked something; it goes with the answer.
  const [earlier, setEarlier] = useState("");

  // A newer change (a swap, a re-plan) makes the last message and its Undo out of date.
  const shown = result?.kind === "changed" && result.plan !== itinerary ? null : result;

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const message = text.trim();
    if (busy) return;
    if (!message) {
      setResult({ kind: "error", text: "Write what you'd like to change first." });
      return;
    }
    setBusy("send");
    setResult(null);
    try {
      const reply = await send(itinerary.trip_id, message, earlier);
      // "Less walking" + "10 minutes": the last words matter most when it gets long.
      const asked = reply.status === "question";
      setEarlier(asked ? `${earlier} ${message}`.trim().slice(-MAX_MESSAGE) : "");
      if (reply.status === "changed") {
        onPlan({ itinerary: reply.itinerary, profile: reply.profile });
        setResult({ kind: "changed", text: reply.message, changeId: reply.change_id, plan: reply.itinerary });
        setText("");
      } else {
        setResult({ kind: "info", text: reply.message });
        if (asked) setText("");
      }
    } catch (err) {
      setResult({ kind: "error", text: messageFor(err) });
    } finally {
      setBusy(null);
    }
  }

  async function handleUndo(changeId: string) {
    setBusy("undo");
    try {
      onPlan(await undo(itinerary.trip_id, changeId));
      setResult({ kind: "info", text: "Undone. Your trip is back to how it was." });
    } catch (err) {
      setResult({ kind: "error", text: err instanceof Error ? err.message : "Couldn't undo that." });
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="panel trip-chat" aria-labelledby="trip-chat-title">
      <h3 id="trip-chat-title" className="trip-chat-title">
        Change this trip
      </h3>
      <form className="trip-chat-form" onSubmit={handleSubmit}>
        <label htmlFor="trip-chat-text" className="field-hint">
          Say one thing to change, for example: "Day 2 is too tiring", "Add a museum on day 1" or "Walk at most 10
          minutes".
        </label>
        <div className="field trip-chat-row">
          <input
            id="trip-chat-text"
            type="text"
            autoComplete="off"
            maxLength={MAX_MESSAGE}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <button type="submit" className="button-primary" disabled={busy !== null}>
            {busy === "send" ? "Changing…" : "Change trip"}
          </button>
        </div>
      </form>
      <div role="status">
        {shown && shown.kind !== "error" && (
          <div className="notice">
            <p>{shown.text}</p>
            {shown.kind === "changed" && (
              <button
                type="button"
                className="button-secondary button-small"
                aria-label="Undo this change"
                disabled={busy !== null}
                onClick={() => handleUndo(shown.changeId)}
              >
                {busy === "undo" ? "Undoing…" : "Undo"}
              </button>
            )}
          </div>
        )}
      </div>
      {shown?.kind === "error" && (
        <p className="field-error" role="alert">
          {shown.text}
        </p>
      )}
    </section>
  );
}
