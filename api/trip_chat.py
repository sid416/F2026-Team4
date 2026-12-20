"""Changing a trip by chat: the change itself and the reply.

The language model (ai/trip_tools.py) only says which tool to use. Everything here is plain
code: the planner makes the change, and the reply is written from the difference between the
plan before and after. Nothing the model wrote reaches the traveler.
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from starlette.requests import Request

from ai.trip_tools import MEALS, PACES
from api.contracts import load_categories, load_schema, validate
from ingest.catalog import load_city, other_names, travel_legs
from optimizer.constraints import to_minutes
from optimizer.lighten import MIN_STOPS, stops_to_drop
from optimizer.scheduler import (
    DINNER_FROM,
    MAX_STOPS_PER_DAY,
    MEAL_CATEGORIES,
    is_not_a_sight,
    must_see_ids,
)
from optimizer.suggest import suggest_for_trip

MAX_MESSAGE = 300  # characters
MESSAGES_A_MINUTE = 5  # per trip
MESSAGES_AN_HOUR = 20  # per trip, and per address
DINNER_REASON = "Dinner time"  # on a stop the planner put in the evening as a meal
NAMES_SHOWN = 4  # a longer list of stops becomes a count

NOT_UNDERSTOOD = (
    "I didn't understand that as a change to this trip, so nothing changed. "
    'Try "day 2 is too tiring", or "remove" and the name of a stop.'
)
ONE_AT_A_TIME = "One change at a time, please. Nothing changed."
CANNOT_DO = (
    "I can't do that. I can make a day lighter, remove a stop, add a place, or change the pace, "
    "the longest walk, the budget, or when your days start and end."
)
TRIES = 5  # places tried for "add a museum" before giving up
COMPARED = 3  # of those that fit, the one that disturbs the day least is used

# (request, itinerary): a trip as the store keeps it.
Version = tuple[dict[str, Any], dict[str, Any]]


class Refused(Exception):
    """The change can't be made; the message says why, in the traveler's words."""


class Question(Refused):
    """Something is missing; the message asks for it."""


class RateLimit:
    """At most `limit` messages per key in `seconds`. In memory, so it is per server process
    and starts again after a restart: a brake on using up the model's free quota."""

    def __init__(self, limit: int, seconds: float, clock=time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self._sent: dict[str, deque[float]] = {}

    def wait(self, key: str) -> float:
        """Seconds until `key` may send again; 0 when it may now."""
        now = self.clock()
        recent = [sent for sent in self._sent.get(key, ()) if now - sent < self.seconds]
        return recent[-self.limit] + self.seconds - now if len(recent) >= self.limit else 0

    def record(self, key: str) -> None:
        now = self.clock()
        # Forget keys that have been quiet, so the list never grows without end.
        for old in [k for k, sent in self._sent.items() if now - sent[-1] >= self.seconds]:
            del self._sent[old]
        self._sent.setdefault(key, deque(maxlen=self.limit)).append(now)


class ChatLimits:
    """The limits on chat messages: a few a minute per trip, and 20 an hour per trip and per
    address. A message counts only when every limit allows it."""

    def __init__(self, clock=time.monotonic):
        self._minute = RateLimit(MESSAGES_A_MINUTE, 60, clock)
        self._trip = RateLimit(MESSAGES_AN_HOUR, 3600, clock)
        self._address = RateLimit(MESSAGES_AN_HOUR, 3600, clock)
        self._lock = threading.Lock()

    def check(self, trip_id: str, ip: str) -> str | None:
        """Count the message and return None, or say how long to wait."""
        with self._lock:
            waits = [
                (self._trip.wait(trip_id), "for this trip"),
                (self._address.wait(ip), "from your connection"),
                (self._minute.wait(trip_id), None),
            ]
            seconds, whose = max(waits, key=lambda wait: wait[0])
            if not seconds:
                self._trip.record(trip_id)
                self._address.record(ip)
                self._minute.record(trip_id)
                return None
        if whose is None:
            return "That's a lot of messages at once. Please wait a minute and try again."
        minutes = math.ceil(seconds / 60)
        return (
            f"You've reached the limit of {MESSAGES_AN_HOUR} chat messages an hour {whose}. "
            f"You can write again in about {minutes} minute{'' if minutes == 1 else 's'}. "
            "Nothing changed, and the buttons on each stop still work."
        )


def client_ip(request: Request) -> str:
    """The address a message is counted under.

    Render puts Cloudflare in front of the app, and Cloudflare sets CF-Connecting-IP itself.
    X-Forwarded-For is never read: Render keeps whatever a visitor wrote in it. Anywhere else
    a visitor could write CF-Connecting-IP too, so it counts only on Render, which sets RENDER.
    """
    host = request.client.host if request.client else "unknown"
    sent = request.headers.get("CF-Connecting-IP") if os.environ.get("RENDER") == "true" else None
    for text in (sent, host):
        try:
            address = ipaddress.ip_address((text or "").strip())
        except ValueError:
            continue
        address = getattr(address, "ipv4_mapped", None) or address  # ::ffff:203.0.113.7
        if address.version == 6:  # one home gets a whole /64 and changes address inside it
            return str(ipaddress.ip_network((address, 64), strict=False))
        return str(address)
    return host


def question(topic: str, itinerary: dict[str, Any]) -> str:
    days = len(itinerary["days"])
    return {
        "day": f"Which day? This trip has Day 1 to Day {days}." if days > 1 else "Day 1?",
        "stop": "Which stop do you mean?",
        "place": "What kind of place? For example a museum, a park or dinner.",
        "value": 'What should it be? For example "10 minutes", "500" or "10:00".',
        "change": "What would you like to change?",
    }[topic]


def _protected(city, request: dict[str, Any], days: int) -> set[str]:
    """The stops a chat change never drops on its own: must-sees and places they picked."""
    profile = request["profile"]
    famous = must_see_ids(city.places, profile, load_categories()["categories"], days)
    return set(famous) | set(profile.get("feedback", {}).get("accepted", []))


def dinners_on(itinerary: dict[str, Any], dates: set[str]) -> list[str]:
    """The restaurants planned as dinner on those days. When such a day is planned again they
    stay dinner: the planner would try them at the first free meal time, and drop one that
    only just misses lunch."""
    return [
        item["place_id"]
        for day in itinerary["days"]
        for item in day["items"]
        if day["date"] in dates and DINNER_REASON in item.get("reasons", [])
    ]


def city_of(request: dict[str, Any]):
    destination = request["destination"]
    return load_city(destination.get("name") or destination.get("city"))


def lighten(trip: dict[str, Any], date: str, replan_day: Callable[..., Version]) -> Version:
    """The trip with fewer stops on `date` (see optimizer/lighten.py), or Refused."""
    request, before = trip["request"], trip["itinerary"]
    dates = [day["date"] for day in before["days"]]
    label = f"Day {dates.index(date) + 1}"
    items = before["days"][dates.index(date)]["items"]
    if len(items) <= MIN_STOPS:
        raise Refused(f"{label} only has {_stops(len(items))}, so I left it as it is.")

    city = city_of(request)
    places = {place["id"]: place for place in city.places}
    protected = _protected(city, request, len(dates))

    on_day = [places[item["place_id"]] for item in items if item["place_id"] in places]
    legs = travel_legs(on_day, int(request["profile"]["max_walk_minutes"]))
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


def _plain(text: str) -> str:
    """Lower case, without accents, punctuation or a first "the", with a space around every
    word. "Sacré-Cœur" and "sacre coeur" come out the same."""
    letters = unicodedata.normalize("NFKD", text.casefold())
    kept = "".join(c for c in letters if not unicodedata.combining(c))
    kept = kept.replace("œ", "oe").replace("æ", "ae")
    words = " ".join(re.findall(r"[^\W_]+", kept)).removeprefix("the ")
    return f" {words} "


def _which(found: list[dict[str, Any]], names_of: dict[str, list[str]], written: str):
    """Of the places that share a name, the ones the traveler can mean.

    A word that only one of them has settles it: "the Vatican ... the museums". Otherwise a
    far less known place drops out: "Trevi" is the fountain, not the neighborhood.
    """
    said = set(written.split())
    words = {
        place["id"]: {word for known in names_of[place["id"]] for word in known.split()}
        for place in found
    }
    told = [
        place
        for place in found
        if any(
            len(word) > 3  # not "di" or "the"
            and not any(word in words[other] for other in words if other != place["id"])
            for word in said & words[place["id"]]
        )
    ]
    if len(told) == 1:
        return told
    fame = {place["id"]: float(place.get("popularity", 0.0)) for place in found}
    return [place for place in found if fame[place["id"]] >= max(fame.values()) / 2]


def _find(name: str, said: str, city, itinerary: dict[str, Any]) -> list[str]:
    """Ids of the places the traveler means: the local name on the map, or an English or
    common one (names.json). The whole name counts before a part of one."""
    wanted, written = _plain(name), _plain(said)
    if not wanted.strip():
        raise Refused(NOT_UNDERSTOOD)
    names_of = {
        place["id"]: [_plain(known) for known in (place["name"], *other_names(place["id"]))]
        for place in city.places
    }
    sights = [place for place in city.places if not is_not_a_sight(place)]
    found = [place for place in sights if wanted in names_of[place["id"]]]
    if wanted not in written:
        # The model may translate what they wrote ("Colosseum" -> "Colosseo"). Any other name
        # is made up.
        found = [p for p in found if any(known in written for known in names_of[p["id"]])]
        if not found:
            raise Refused(NOT_UNDERSTOOD)
        # What they wrote may name other places too ("the Vatican"): the model doesn't choose.
        shared = {known for p in found for known in names_of[p["id"]] if known in written}
        found = [p for p in sights if shared.intersection(names_of[p["id"]])]
    if found:
        found = _which(found, names_of, written)
    found = found or [p for p in sights if any(wanted in known for known in names_of[p["id"]])]
    if not found:
        raise Refused(
            f'I couldn\'t find "{name.strip()}" in this city\'s places, so nothing changed. '
            'Try the name on the map, or a kind of place such as "a museum".'
        )
    found.sort(key=lambda place: (-float(place.get("popularity", 0.0)), place["id"]))
    names = list(dict.fromkeys(place["name"] for place in found))
    if len(names) > 1:
        english = {place["name"]: other_names(place["id"])[:1] for place in reversed(found)}
        shown = [f"{n} ({english[n][0]})" if english[n] else n for n in names[:3]]
        raise Question(f"Which one do you mean: {', '.join(shown[:-1])} or {shown[-1]}?")
    day_of = {i["place_id"]: n for n, d in enumerate(itinerary["days"], 1) for i in d["items"]}
    # Two places can share a name (the Colosseo and a cafe): they mean the famous one.
    if found[0]["id"] in day_of:
        raise Refused(f"{names[0]} is already on Day {day_of[found[0]['id']]}.")
    return [place["id"] for place in found if place["id"] not in day_of][:TRIES]


def add_place(
    trip: dict[str, Any],
    date: str,
    kind: str | None,
    name: str | None,
    said: str,
    replan_with: Callable[..., Version],
) -> Version:
    """The trip with one more place on `date`, or Refused when none fits.

    The candidates come from the city's data: the places with that name, or the best of that
    kind. Of the first few the planner can really put on the day (at the right meal), the one
    that pushes the fewest other stops around is used.
    """
    request, before = trip["request"], trip["itinerary"]
    dates = [day["date"] for day in before["days"]]
    index = dates.index(date)
    label = f"Day {index + 1}"
    city = city_of(request)
    places = {place["id"]: place for place in city.places}
    items = before["days"][index]["items"]

    def meal_of(item: dict[str, Any]) -> str | None:
        categories = set(places.get(item["place_id"], {}).get("categories", []))
        if not categories or not categories <= MEAL_CATEGORIES:
            return None
        return "lunch" if to_minutes(item["start"]) < DINNER_FROM else "dinner"

    if kind in MEALS:
        planned = next((item["name"] for item in items if meal_of(item) == kind), None)
        if planned:
            raise Refused(f"{label} already has {kind}, at {planned}.")
    if len(items) >= MAX_STOPS_PER_DAY:
        raise Refused(f"{label} already has {_stops(len(items))}, so I left it as it is.")

    if name:
        candidates = _find(name, said, city, before)
    else:
        category = "restaurant" if kind in MEALS else kind
        found = suggest_for_trip(request, before, day=date, kind=category)
        candidates = [place["place_id"] for place in found][:TRIES]

    had = {item["place_id"] for item in items}
    protected = _protected(city, request, len(dates)) & had
    fitting: list[tuple[int, Version]] = []  # (other stops that came or went, the trip)
    for pid in candidates:
        changed, after = replan_with(trip, pid, date, dinner=kind == "dinner")
        now = {item["place_id"]: item for item in after["days"][index]["items"]}
        if pid not in now or not protected <= now.keys():
            continue
        if kind in MEALS and meal_of(now[pid]) != kind:
            continue
        fitting.append((len(had ^ (now.keys() - {pid})), (changed, after)))
        if fitting[-1][0] == 0 or len(fitting) == COMPARED:
            break
    if fitting:
        return min(fitting, key=lambda option: option[0])[1]

    if name:
        what = places[candidates[0]]["name"]
    elif kind in MEALS:
        what = str(kind)
    else:
        what = f"{'an' if str(kind)[0] in 'aeiou' else 'a'} {str(kind).replace('_', ' ')}"
    raise Refused(
        f"I couldn't fit {what} into {label} with the opening hours, your walking limit, your "
        "budget and the time left, so nothing changed."
    )


SETTING_LABELS = {
    "pace": "Pace",
    "max_walk_minutes": "Longest walk between stops",
    "budget": "Budget",
    "day_start": "Day start",
    "day_end": "Day end",
}


def _shown(name: str, profile: dict[str, Any]) -> str:
    """A setting's value, the way the trip form shows it."""
    value = profile[name]
    if name == "pace":
        return min(PACES, key=lambda word: abs(PACES[word] - value)).capitalize()
    if name == "max_walk_minutes":
        return f"{value} min"
    if name == "budget":
        return f"{value['total']:,.2f}".removesuffix(".00") + f" {value['currency']}"
    return value


def _read_setting(name: str, value: Any, profile: dict[str, Any]) -> Any:
    """The new value as the profile keeps it. ValueError when it isn't one at all."""
    text = str(value).strip().casefold()
    if name == "pace" and text in PACES:
        return PACES[text]
    if name in ("day_start", "day_end"):
        return text.zfill(5)  # "9:30" -> "09:30"
    number = float(text.replace(",", ""))
    if not math.isfinite(number):
        raise ValueError(text)
    if name == "budget":
        return {**profile["budget"], "total": number}
    if name == "max_walk_minutes":
        return int(number) if number.is_integer() else number
    return number


def _allowed(name: str) -> str:
    """What a setting may be, with the limits of the traveler-profile contract."""
    rules = load_schema("traveler-profile")["properties"][name]
    if name == "pace":
        return f"The pace can be {', '.join(list(PACES)[:-1])} or {list(PACES)[-1]}."
    if name == "max_walk_minutes":
        low, high = rules["minimum"], rules["maximum"]
        return f"The longest walk must be a whole number of minutes from {low} to {high}."
    if name == "budget":
        return f"The budget must be a number, {rules['properties']['total']['minimum']} or more."
    return "The time must be between 00:00 and 23:59, like 09:30."


SMALL_NUMBERS = {
    word: number
    for number, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen".split()
    )
} | {
    word: 10 * number
    for number, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2
    )
}
A_DAY = re.compile(rf"\bday\s+(?:\d+|{'|'.join(SMALL_NUMBERS)})\b")


def _numbers_in_words(text: str) -> set[int]:
    """"two thousand five hundred" -> {2500}."""
    found: set[int] = set()
    total, current = 0, None  # current: the number being read, None between numbers
    for word in [*re.findall(r"[a-z]+", text), ""]:
        if word in SMALL_NUMBERS:
            current = (current or 0) + SMALL_NUMBERS[word]
        elif word == "hundred":
            current = (current or 1) * 100
        elif word == "thousand":
            total, current = total + (current or 1) * 1000, 0
        elif not (word == "and" and current is not None):
            if current is not None:
                found.add(total + current)
            total, current = 0, None
    return found


def _gave_a_value(value: Any, said: str) -> bool:
    """True when the traveler wrote a value themselves, so it is not the model's guess."""
    text = A_DAY.sub(" ", said.casefold())  # the 2 of "day 2" is not a value
    if re.search(r"\d|noon|midday|midnight|hour", text):
        return True
    # In words it must be this very number: "make one thing cheaper" has no budget in it.
    numbers = _numbers_in_words(text)
    hour, colon, _ = str(value).partition(":")
    if colon:  # "ten" is 10:00 or 22:00
        return hour.isdigit() and int(hour) % 12 in {number % 12 for number in numbers}
    try:
        return float(str(value).replace(",", "")) in numbers
    except ValueError:
        return False


def change_setting(
    trip: dict[str, Any],
    name: str,
    value: Any,
    said: str,
    replan_all: Callable[[dict[str, Any]], Version],
) -> tuple[Version, str]:
    """((request, itinerary), "Pace Balanced → Relaxed.") with one setting changed, or Refused."""
    request = deepcopy(trip["request"])
    profile = request["profile"]
    # "Walk less" has no value in it, so one from the model would be its own guess.
    if name != "pace" and not _gave_a_value(value, said):
        raise Question(question("value", trip["itinerary"]))
    old = _shown(name, profile)
    try:
        profile[name] = _read_setting(name, value, profile)
    except ValueError as exc:
        raise Refused(f"{_allowed(name)} Nothing changed.") from exc
    if validate("traveler-profile", profile):
        raise Refused(f"{_allowed(name)} Nothing changed.")
    if to_minutes(profile["day_end"]) <= to_minutes(profile["day_start"]):
        was = trip["request"]["profile"]
        raise Refused(
            "The day has to end after it starts, so nothing changed. "
            f"Your days run from {was['day_start']} to {was['day_end']}."
        )
    new = _shown(name, profile)
    label = SETTING_LABELS[name]
    if new == old:
        raise Refused(f"{label} is already {new}, so nothing changed.")
    request, after = replan_all(request)
    if not any(day["items"] for day in after["days"]):
        raise Refused(f"With {label.lower()} {new}, no stop would fit, so nothing changed.")
    return (request, after), f"{label} {old} → {new}."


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


def _trip_changes(before: dict[str, Any], after: dict[str, Any]) -> str:
    old = {item["place_id"]: (day["date"], item) for day in before["days"] for item in day["items"]}
    new = {item["place_id"]: (day["date"], item) for day in after["days"] for item in day["items"]}
    gone = [item for pid, (_, item) in old.items() if pid not in new]
    came = [item for pid, (_, item) in new.items() if pid not in old]
    moved = sum(old[pid][0] != new[pid][0] for pid in old.keys() & new.keys())
    changes = [f"removed {_names(gone)}"] if gone else []
    changes += [f"added {_names(came)}"] if came else []
    changes += [f"moved {_stops(moved)} to another day"] if moved else []
    text = ", ".join(changes)
    return f"{text[0].upper()}{text[1:]}."


def summary(before: dict[str, Any], after: dict[str, Any]) -> str | None:
    """One line on what changed, read from the two plans. None when every day kept its stops.

    "Day 2: removed Piazza Navona. Walking 27 → 20 min." When several days changed, the
    whole trip is compared instead: "Removed A, added B, moved 2 stops to another day."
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
    if len(parts) > 1:
        parts = [_trip_changes(before, after)]
    was, now = _walking(old_days), _walking(new_days)
    parts.append(f"Walking {was} → {now} min." if was != now else f"Walking still {now} min.")
    return " ".join(parts)
