"""Changing a trip by chat: the change itself and the reply.

The language model (ai/trip_tools.py) only says which tool to use. Everything here is plain
code: the planner makes the change, and the reply is written from the difference between the
plan before and after. Nothing the model wrote reaches the traveler.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from api.contracts import load_categories
from ingest.catalog import load_city, travel_legs
from optimizer.lighten import MIN_STOPS, stops_to_drop
from optimizer.scheduler import must_see_ids

MAX_MESSAGE = 300  # characters
NAMES_SHOWN = 4  # a longer list of stops becomes a count

NOT_UNDERSTOOD = (
    "I didn't understand that as a change to this trip, so nothing changed. "
    'Try "day 2 is too tiring", or "remove" and the name of a stop.'
)
ONE_AT_A_TIME = "One change at a time, please. Nothing changed."

# (request, itinerary): a trip as the store keeps it.
Version = tuple[dict[str, Any], dict[str, Any]]


class Refused(Exception):
    """The change can't be made; the message says why, in the traveler's words."""


class RateLimit:
    """At most `limit` messages per trip in `seconds`. In memory, so it is per server process
    and starts again after a restart: a brake on one trip using up the model's free quota."""

    def __init__(self, limit: int = 5, seconds: float = 60, clock=time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self._sent: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            # Forget trips that have been quiet, so the list never grows without end.
            for old in [k for k, sent in self._sent.items() if now - sent[-1] >= self.seconds]:
                del self._sent[old]
            sent = self._sent.setdefault(key, deque())
            while sent and now - sent[0] >= self.seconds:
                sent.popleft()
            if len(sent) >= self.limit:
                return False
            sent.append(now)
            return True


def lighten(trip: dict[str, Any], date: str, replan_day: Callable[..., Version]) -> Version:
    """The trip with fewer stops on `date` (see optimizer/lighten.py), or Refused."""
    request, before = trip["request"], trip["itinerary"]
    dates = [day["date"] for day in before["days"]]
    label = f"Day {dates.index(date) + 1}"
    items = before["days"][dates.index(date)]["items"]
    if len(items) <= MIN_STOPS:
        raise Refused(f"{label} only has {_stops(len(items))}, so I left it as it is.")

    profile = request["profile"]
    destination = request["destination"]
    city = load_city(destination.get("name") or destination.get("city"))
    places = {place["id"]: place for place in city.places}
    protected = set(
        must_see_ids(city.places, profile, load_categories()["categories"], len(dates))
    ) | set(profile.get("feedback", {}).get("accepted", []))

    on_day = [places[item["place_id"]] for item in items if item["place_id"] in places]
    legs = travel_legs(on_day, int(profile["max_walk_minutes"]))
    dropped = stops_to_drop(
        items, places, protected, lambda a, b: legs.get((a, b), {}).get("minutes", 0)
    )
    if not dropped:
        raise Refused(
            f"Every stop on {label} is a must-see or a place you picked, so I left it as it is. "
            "You can remove one by name."
        )
    keep = [item["place_id"] for item in items if item["place_id"] not in dropped]
    request, after = replan_day(trip, date, limit=len(keep), stops=keep)
    planned = {item["place_id"] for item in after["days"][dates.index(date)]["items"]}
    if (protected & set(keep)) - planned:
        raise Refused(
            f"I couldn't make {label} lighter without losing a must-see or a place you picked, "
            "so I left it as it is."
        )
    return request, after


def _stops(count: int) -> str:
    return f"{count} stop" if count == 1 else f"{count} stops"


def _names(items: list[dict[str, Any]]) -> str:
    if len(items) > NAMES_SHOWN:
        return _stops(len(items))
    names = [item.get("name") or item["place_id"] for item in items]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _walking(days: list[dict[str, Any]]) -> int:
    legs = [item.get("travel_from_prev", {}) for day in days for item in day["items"]]
    return round(sum(leg.get("walk_minutes", 0) for leg in legs))


def summary(before: dict[str, Any], after: dict[str, Any]) -> str | None:
    """One line on what changed, read from the two plans. None when every day kept its stops.

    "Day 2: removed Piazza Navona. Walking 27 → 20 min."
    """
    parts, old_days, new_days = [], [], []
    for number, (old, new) in enumerate(zip(before["days"], after["days"], strict=True), 1):
        had = {item["place_id"] for item in old["items"]}
        has = {item["place_id"] for item in new["items"]}
        if had == has:
            continue
        old_days.append(old)
        new_days.append(new)
        gone = [item for item in old["items"] if item["place_id"] not in has]
        came = [item for item in new["items"] if item["place_id"] not in had]
        changes = [f"removed {_names(gone)}"] if gone else []
        changes += [f"added {_names(came)}"] if came else []
        parts.append(f"Day {number}: {', '.join(changes)}.")
    if not parts:
        return None
    was, now = _walking(old_days), _walking(new_days)
    parts.append(f"Walking {was} → {now} min." if was != now else f"Walking still {now} min.")
    return " ".join(parts)
