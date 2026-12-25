
"""Constraint-aware Wanderwise itinerary scheduler."""

from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from datetime import date
from typing import Any

from optimizer.constraints import (
    budget_allows,
    daily_active_minutes,
    date_range,
    rest_minutes,
    to_hhmm,
    to_minutes,
    visit_in_windows,
)
from optimizer.scoring import matched_interests, recommendation_reason, score
from optimizer.travel import travel_between

# Known opening hours are a hard constraint (checked in available_visit).
# Inferred or unknown hours are allowed, but a place with verified hours is
# preferred over an otherwise equal place whose hours are only a guess.
HOURS_PENALTY = {"known": 0.0, "inferred": 0.1, "unknown": 0.2}

# Interest mix. Over the trip, each interest should get a share of the stops in
# proportion to its weight (art 0.5 gets about half as many stops as history 1.0).
# A stop that would push an interest past its share is penalized, and so is a second
# stop for the same interest on the same day.
MIX_PENALTY = 0.2
SAME_DAY_PENALTY = 0.08

# Days are filled by the traveler's active hours, not a fixed number of stops. This is
# only a safety cap.
MAX_STOPS_PER_DAY = 10

# Prefer a stop that can start soon. A place that only opens much later (a bar at 18:00)
# is chosen only when nothing closer in time fits, so the afternoon is not skipped.
MAX_PREFERRED_WAIT = 60

# Meals. A food-loving traveler gets lunch and dinner at a restaurant at meal times
# (restaurants may only start at 12:00-14:30 or 19:00-21:30, see constraints.TIME_WINDOWS).
# A meal is a need, not just an interest, so it is not held back by the interest mix.
MEAL_BONUS = 0.25
MEAL_CATEGORIES = {"restaurant"}
DINNER_FROM = 17 * 60  # a meal that starts earlier is lunch

# Evenings. When the day runs past 20:00, part of the active time is kept for the
# evening (dinner, a bar), so the plan is not used up by 17:00.
EVENING_START = 18 * 60
EVENING_RESERVE = 150

# Rain: an outdoor stop on a day when rain is likely counts for this much less, enough
# for a museum or a cafe to win the slot, not so much that a rainy day stays empty.
RAIN_OUTDOOR_PENALTY = 0.35

# Only the best-scoring places are considered for scheduling. A city can have thousands of
# places; no trip needs more than this, and it keeps the travel matrix small (300 places
# = about 90,000 legs).
MAX_CANDIDATES = 300

# Priorities when a day is filled, from the top: a place the traveler picked, a stop they
# kept, a city's must-see, then everything else. A place's quality is 0-1, so each level's
# bonus lifts it above every place of the level below, whatever the qualities (and like
# the penalties, none of them ever breaks opening hours, the budget or the walking limit):
#   picked   3.0 + quality  (3.0-4.0)
#   kept     2.0 + quality  (2.0-3.0)
#   must-see 1.5 + 0.4 * quality  (1.5-1.9: the ranker still orders must-sees among themselves)
#   other    quality        (0.0-1.0)

# Places the traveler picked themselves (swap a stop, add a place, undo a removal) arrive as
# feedback "accepted". They must be visited whenever they fit: this bonus outweighs every
# penalty above, so a picked place takes the first slot where it is open, reachable and
# affordable.
MUST_VISIT_BONUS = 3.0

# A stop the traveler kept on a day that is being re-planned (they removed or swapped
# another stop, or added a place there). It also outweighs every penalty, so it stays on
# its day, but less than a place they just picked: if the day is full, the new place wins.
STAY_BONUS = 2.0

# A city's most famous sights (the Colosseum, St. Peter's, the Louvre) belong in a trip that
# shares their interest, even when the trained ranker scores them no higher than a minor
# fountain: its scores for well-known sights are nearly flat, and a short visit then beats
# a long one. So a must-see starts above the best other place (1.0) and keeps a share of
# its own quality, so the ranker still decides between two must-sees. It comes before any
# other place, and after anything the traveler picked or kept.
MUST_SEE_BASE = 1.5
MUST_SEE_QUALITY_SHARE = 0.4
# Food, drink and shops are never a must-see (same list as ingest.dedupe.VENUE_CATEGORIES).
VENUE_CATEGORIES = {"restaurant", "cafe", "bakery", "bar", "nightclub", "shop"}
# "Famous" is relative to the city: its top places by popularity, food, drink and shops
# left out, and only clearly popular ones (a small town's top ten may be nothing special).
MUST_SEE_POOL = 10
MUST_SEE_MIN_POPULARITY = 0.6
# At most this many per day of the trip, and in all, so a short trip is not only monuments.
MUST_SEE_PER_DAY = 2
MUST_SEE_MAX = 6
# One must-see per spot: St. Peter's Square, right in front of the basilica, does not take
# a second slot from the Vatican Museums. (It can still be planned like any other place.)
MUST_SEE_SAME_SPOT_M = 400.0
# Only for an interest the traveler rates at least "Some": a food lover who gave history a
# little weight still gets the cafe first, not the palace.
MUST_SEE_MIN_INTEREST = 0.5

# Places the map tags as a landmark (often an old or listed building) that a traveler
# cannot visit: a working jail, a police station, a hospital, a graveyard. They match history
# and architecture like a palace does, so the rule score and the ranker both rate them highly
# (Chanchalguda Central Jail ranked 30th of 1,385 places in Hyderabad).
NOT_A_SIGHT = re.compile(
    r"\b(jail|prison|penitentiary|correctional|detention centre|detention center"
    r"|police station|police headquarters|hospital|graveyard|burial ground|crematorium)\b",
    re.IGNORECASE,
)

# A former prison turned museum or memorial (Cellular Jail, Alcatraz, Kilmainham Gaol)
# is a real sight, so these keep a place in.
STILL_A_SIGHT = re.compile(r"\b(museum|memorial|heritage)\b", re.IGNORECASE)
SIGHT_CATEGORIES = {"museum", "gallery"}

TravelMatrix = dict | Callable[[list[dict[str, Any]]], dict]
Scorer = Callable[..., float]


def is_not_a_sight(place: dict[str, Any]) -> bool:
    """True for a place whose name says it is closed to visitors (a jail, a hospital)."""
    name = place.get("name", "")
    if not NOT_A_SIGHT.search(name):
        return False
    if SIGHT_CATEGORIES.intersection(place.get("categories", [])):
        return False
    return not STILL_A_SIGHT.search(name)


def must_see_eligible(
    place: dict[str, Any],
    interest_weights: dict[str, float],
    category_map: dict[str, list[str]],
) -> bool:
    """True when the place serves an interest the traveler rates at least "Some"."""
    return any(
        float(interest_weights.get(name, 0.0)) >= MUST_SEE_MIN_INTEREST
        for name in matched_interests(place, category_map)
    )


def must_sees(
    places: list[dict[str, Any]],
    candidate_ids: set[str],
    popularity_of: dict[str, float],
    days: int,
) -> list[str]:
    """Ids of the city's famous sights this trip should include, most famous first.

    Only places that are candidates (they match an interest the traveler did not skip, and
    were neither avoided nor removed) qualify, so a museum hater never gets the Louvre.
    """
    famous = sorted(
        (
            p
            for p in places
            if p["categories"]
            and p["categories"][0] not in VENUE_CATEGORIES
            and popularity_of.get(p["id"], 0.0) >= MUST_SEE_MIN_POPULARITY
        ),
        key=lambda p: (-popularity_of[p["id"]], p["id"]),
    )[:MUST_SEE_POOL]
    limit = min(MUST_SEE_MAX, MUST_SEE_PER_DAY * max(days, 1))
    chosen: list[dict[str, Any]] = []
    for place in famous:
        if len(chosen) == limit:
            break
        if place["id"] not in candidate_ids:
            continue
        # Only a more famous neighbour takes the spot: two equally famous places next to each
        # other both stay, rather than one being picked by its id.
        if any(
            popularity_of[other["id"]] > popularity_of[place["id"]]
            and _metres(place, other) < MUST_SEE_SAME_SPOT_M
            for other in chosen
        ):
            continue
        chosen.append(place)
    return [place["id"] for place in chosen]


def must_see_ids(
    places: list[dict[str, Any]],
    profile: dict[str, Any],
    category_map: dict[str, list[str]],
    days: int,
) -> list[str]:
    """The must-sees of a trip that is already planned, by the same rules as schedule()."""
    rejected = set(profile.get("feedback", {}).get("rejected", []))
    candidates = {
        place["id"]
        for place in places
        if place["id"] not in rejected
        and not is_not_a_sight(place)
        and must_see_eligible(place, profile.get("interests", {}), category_map)
        and score(place, profile, category_map) > 0
    }
    popularity = {place["id"]: float(place.get("popularity", 0.0)) for place in places}
    return must_sees(places, candidates, popularity, days)


def _metres(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Straight-line distance between two places, in metres."""
    lat1, lat2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat, dlon = lat2 - lat1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def _shortlist(
    candidates: list[dict[str, Any]],
    quality_of: dict[str, float],
    top_interest_of: dict[str, str],
    limit: int,
) -> list[dict[str, Any]]:
    """The best `limit` places, taken in turn from each interest the traveler has.

    A plain top-N by score can be all one kind: a city has thousands of restaurants, so a
    food lover's top 300 would hold no sights at all and every day would be meals.
    """
    by_interest: dict[str, list[dict[str, Any]]] = {}
    for place in sorted(candidates, key=lambda p: quality_of[p["id"]], reverse=True):
        by_interest.setdefault(top_interest_of[place["id"]], []).append(place)

    picked: list[dict[str, Any]] = []
    queues = list(by_interest.values())
    while queues and len(picked) < limit:
        for queue in queues:
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
        queues = [queue for queue in queues if queue]

    picked.sort(key=lambda place: quality_of[place["id"]], reverse=True)
    return picked


def _ranker_quality(
    candidates: list[dict[str, Any]],
    profile: dict[str, Any],
    scorer: Scorer,
) -> dict[str, float]:
    """The ranker's order as a 0-1 quality: best place 1.0, worst 0.0.

    A learning-to-rank model's raw scores only mean something compared with each other,
    so they are turned into a rank percentile that the scheduler's penalties (hours,
    interest mix, travel, waiting) can be weighed against.
    """
    raw = {place["id"]: float(scorer(place, profile)) for place in candidates}
    ordered = sorted(raw, key=raw.get)
    if len(ordered) == 1:
        return {ordered[0]: 1.0}
    return {pid: rank / (len(ordered) - 1) for rank, pid in enumerate(ordered)}


def _open_hours(place: dict[str, Any], day: str) -> dict[str, Any]:
    """{"open_hours": [[open, close], ...]} for the visit's weekday, when the hours are
    verified or estimated, so the traveler sees when the place opens and closes."""
    hours = place["hours"]
    if hours.get("confidence") not in ("known", "inferred"):
        return {}
    windows = hours.get(date.fromisoformat(day).strftime("%a").lower())
    return {"open_hours": [list(w) for w in windows]} if windows else {}


# ---- Why each stop is in the plan ------------------------------------------------------
# Short, factual reasons shown next to a stop ("Open until 7:30 PM · Within budget · One
# of the city's must-sees"). Every one comes from the scheduler's own data, never from a
# language model, so each can be checked against the stop. Travel and interests are left
# out: the stop already shows both.


def _clock(hhmm: str) -> str:
    """"19:30" -> "7:30 PM", the way the website shows times."""
    hours, minutes = hhmm.split(":")
    hour = int(hours)
    return f"{hour % 12 or 12}:{minutes} {'AM' if hour < 12 else 'PM'}"


def _hours_reason(item: dict[str, Any]) -> str | None:
    """"Open until 7:30 PM" for the opening window the visit falls in. Estimated hours say
    "Usually open until ...". None when the stop has no hours to go by."""
    windows = item.get("open_hours")
    if not windows:
        return None
    if len(windows) == 1 and windows[0][0] == "00:00" and windows[0][1] >= "23:59":
        text = "open 24 hours"
    else:
        close = next((c for o, c in windows if o <= item["start"] < c), None)
        if close is None:
            return None
        text = f"open until {'midnight' if close >= '23:59' else _clock(close)}"
    if item.get("confidence") == "inferred":
        return f"Usually {text}"
    return text[0].upper() + text[1:]


def stop_reasons(
    item: dict[str, Any],
    *,
    budget_applies: bool = True,
    indoor_in_rain: bool = False,
    meal: str | None = None,
    must_see: bool = False,
    picked: bool = False,
) -> list[str]:
    """Why this stop is in the plan, as short facts in a fixed order: opening hours,
    price, weather, meal, then must-see or picked.

    The hours always come first, so they can be rebuilt when street routing re-times a day.
    """
    hours = _hours_reason(item)
    reasons = [hours] if hours else []
    if item["cost"] == 0 and item.get("cost_confidence") == "known":
        reasons.append("Free")
    elif budget_applies and item["cost"] > 0:
        # Every stop is checked against what is left of the budget before it goes in.
        reasons.append("Within budget")
    if indoor_in_rain:
        reasons.append("Indoors on a rainy day")
    if meal:
        reasons.append(f"{meal.capitalize()} time")
    if must_see:
        reasons.append("One of the city's must-sees")
    elif picked:
        reasons.append("You picked this place")
    return reasons


def _refresh_hours_reason(before: dict[str, Any], after: dict[str, Any]) -> None:
    """After street routing re-timed a stop (`before` -> `after`), rebuild the hours
    reason so "Open until ..." names the window the new visit time falls in."""
    reasons = after.get("reasons")
    if reasons is None:
        return
    rest = reasons[1:] if _hours_reason(before) else reasons
    hours = _hours_reason(after)
    after["reasons"] = ([hours] if hours else []) + rest


def _empty_days_note(empty: list[int], placed: int, city: str, *, places_left: bool) -> str:
    """Why these days (1 = the first day) have no stops."""
    numbers = [str(n) for n in empty]
    days = (
        f"Days {', '.join(numbers[:-1])} and {numbers[-1]}"
        if len(numbers) > 1
        else f"Day {numbers[0]}"
    )
    if places_left:
        return (
            f"Nothing is planned on {days}: the places left are closed, too far or over budget, "
            "or don't fit the hours you chose."
        )
    found = "1 place" if placed == 1 else f"{placed} places"
    return (
        f"We only found {found} in {city} that {'matches' if placed == 1 else 'match'} this trip, "
        f"so nothing is planned on {days}. A shorter trip or a bigger town nearby may work better."
    )


def schedule(
    places: list[dict[str, Any]],
    profile: dict[str, Any],
    dates: list[str],
    travel_matrix: TravelMatrix | None = None,
    category_map: dict[str, list[str]] | None = None,
    destination: dict[str, Any] | None = None,
    trip_id: str | None = None,
    scorer: Scorer | None = None,
    weather: dict[str, dict] | None = None,
    must_visit_on: dict[str, str] | None = None,
    keep_days: dict[str, list[dict[str, Any]]] | None = None,
    day_limits: dict[str, int] | None = None,
    evening: list[str] | None = None,
) -> dict[str, Any]:
    """Produce an itinerary matching the existing JSON contract.

    `keep_days` = {date: that day's items from the previous itinerary} re-plans only the
    other days: a kept day comes back exactly as it was, and its places, cost and interests
    count before anything is re-planned, so a re-planned day never repeats a kept place,
    overspends the budget or unbalances the mix. A kept day that holds a rejected place, or
    a place no longer in the city's data, is re-planned instead.

    Places in the profile's feedback "accepted" list were picked by the traveler (swap,
    add, undo a removal), so they are must-visit: scheduled whenever they fit, even if they
    match none of the stated interests. `must_visit_on` = {place_id: date} asks for a picked
    place on a given day (the day of the stop it replaces); it goes on a later day only if
    that day has no room, never on an earlier one. A picked place that fits nowhere is named
    in a warning.

    `day_limits` = {date: most stops} keeps a day light ("day 2 is too tiring"): it never
    gets more stops than that, and the last places on it go to the stops the traveler is
    keeping there, not to something new. The day carries its limit as `max_stops`.

    `evening` lists places that may only start in the evening: the restaurant the traveler
    asked for as dinner is not planned as lunch.

    `weather` is {date: {"summary", "rainy", ...}} from the Data team's forecast. On a rainy
    day, outdoor stops (parks, viewpoints, markets...) are worth less, so indoor ones fill
    that day and the outdoor ones go to drier days. Each day carries its weather.

    `scorer` is the trained ranker's score(place, profile) (ranker.model.get_scorer()).
    When given, it decides how good each shortlisted place is; without it (no trained
    model yet) the rule-based score() does. The rule score still decides which places
    are candidates at all (avoided places and places matching no interest are out).

    `travel_matrix` is either a ready {(from_id, to_id): {"minutes", "mode"}} dict, or a
    function that builds one for the candidate places (the Data team's travel_legs).
    Without one, travel times are estimated from straight-line distance.
    Pass `trip_id` when re-planning an existing trip so it keeps its id.
    """

    category_map = category_map or {}
    destination = destination or {
        "name": "Unknown",
        "lat": 0.0,
        "lon": 0.0,
    }

    if not dates:
        raise ValueError("At least one travel date is required")

    day_start = to_minutes(profile["day_start"])
    day_end = to_minutes(profile["day_end"])

    if day_end <= day_start:
        raise ValueError("day_end must be after day_start")

    active_minutes = daily_active_minutes(profile)

    budget = float(profile["budget"]["total"])
    budget_currency = profile["budget"]["currency"]

    # Prices are in the city's own currency (INR in an Indian city), whatever currency the
    # budget was typed in. There is no exchange-rate source, so never convert silently.
    price_currencies = Counter(place["cost"]["currency"] for place in places)
    currency = (
        price_currencies.most_common(1)[0][0] if price_currencies else budget_currency
    )
    budget_applies = budget_currency == currency
    if not budget_applies:
        budget = float("inf")
    walking_limit = int(profile["max_walk_minutes"])
    rest = rest_minutes(float(profile["pace"]))
    evening_reserve = EVENING_RESERVE if day_end >= 20 * 60 else 0
    daytime_minutes = max(0, active_minutes - evening_reserve)
    rejected = set(profile.get("feedback", {}).get("rejected", []))
    must_visit = [
        pid for pid in profile.get("feedback", {}).get("accepted", []) if pid not in rejected
    ]
    must_visit_on = must_visit_on or {}
    # A place asked for on a given day that the traveler did not just pick: a stop they
    # kept on a day being re-planned. It stays on that day when it fits.
    stay = {pid for pid in must_visit_on if pid not in rejected and pid not in must_visit}

    # Score every place once. score() already returns 0 for avoided places and
    # for places that match none of the traveler's interests.
    quality_of: dict[str, float] = {}
    skipped_currency = 0
    candidates: list[dict[str, Any]] = []

    for place in places:
        if place["id"] in rejected:
            continue

        # Never schedule a jail or a hospital, however the ranker scores it.
        if is_not_a_sight(place):
            continue

        # A stray price in another currency cannot be added to the trip total.
        if place["cost"]["currency"] != currency:
            skipped_currency += 1
            continue

        quality = score(place, profile, category_map)
        if quality <= 0:
            # A place the traveler picked stays in even when it matches no interest.
            if place["id"] not in must_visit and place["id"] not in stay:
                continue
            quality = 0.0

        quality_of[place["id"]] = quality
        candidates.append(place)

    # The interest each place serves best, used to keep days varied.
    interest_weights = profile.get("interests", {})
    top_interest_of = {
        place["id"]: max(
            matched_interests(place, category_map) or {"picked"},
            key=lambda name: interest_weights.get(name, 0.0),
        )
        for place in candidates
    }

    famous = set(
        must_sees(
            places,
            {
                place["id"]
                for place in candidates
                if must_see_eligible(place, interest_weights, category_map)
            },
            {place["id"]: float(place.get("popularity", 0.0)) for place in places},
            len(dates),
        )
    )
    picked = [
        place
        for place in candidates
        if place["id"] in must_visit or place["id"] in stay or place["id"] in famous
    ]
    candidates = _shortlist(candidates, quality_of, top_interest_of, MAX_CANDIDATES)
    # A picked place or a must-see is always considered, even when the shortlist would
    # have cut it.
    shortlisted = {place["id"] for place in candidates}
    candidates += [place for place in picked if place["id"] not in shortlisted]

    # "Match" shown to the traveler stays the rule score: how well a place fits their
    # stated interests, on a 0-1 scale people can read.
    match_of = dict(quality_of)

    if scorer is not None and candidates:
        quality_of.update(_ranker_quality(candidates, profile, scorer))

    # Every interest of the traveler's that each place can count towards.
    positive = {name: float(w) for name, w in interest_weights.items() if float(w) > 0}
    weight_sum = sum(positive.values()) or 1.0
    serves_of = {
        place["id"]: sorted(
            (name for name in matched_interests(place, category_map) if name in positive),
            key=lambda name: -positive[name],
        )
        for place in candidates
    }
    trip_counts: Counter = Counter()
    trip_stops = 0

    def mix_choice(place_id: str, today: Counter) -> tuple[str, float]:
        """The interest this stop counts towards, and the penalty for the mix."""
        def over(name: str) -> float:
            expected = positive[name] / weight_sum * (trip_stops + 1)
            return trip_counts[name] + 1 - expected

        # Count the stop towards whichever of its interests is furthest below its share:
        # a museum can count as art once history already has enough stops.
        if not serves_of[place_id]:
            # A picked place that matches no interest counts towards none of them.
            return "picked", 0.0
        serves = min(serves_of[place_id], key=over)
        penalty = MIX_PENALTY * max(0.0, over(serves)) + SAME_DAY_PENALTY * today[serves]
        return serves, penalty

    if callable(travel_matrix):
        travel_matrix = travel_matrix(candidates)

    used: set[str] = set()
    days_out: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_cost = 0.0
    total_walking = 0
    total_quality = 0.0
    estimated_travel = False
    unknown_hours = 0
    estimated_hours = 0
    unknown_costs = 0
    estimated_costs = 0

    day_limits = day_limits or {}
    evening = evening or []
    weather = weather or {}
    from ingest.weather import is_outdoor

    # Days the traveler did not touch: count them first, so the days being re-planned
    # see what the whole trip already uses.
    by_id = {place["id"]: place for place in places}
    kept: dict[str, list[dict[str, Any]]] = {}
    for day, day_items in (keep_days or {}).items():
        if day not in dates or any(
            item["place_id"] in rejected or item["place_id"] not in by_id for item in day_items
        ):
            continue
        kept[day] = [deepcopy(item) for item in day_items]
        for item in day_items:
            place = by_id[item["place_id"]]
            used.add(place["id"])
            serves = next(
                (name for name in sorted(matched_interests(place, category_map),
                                         key=lambda n: -positive.get(n, 0.0))
                 if name in positive),
                "picked",
            )
            trip_counts[serves] += 1
            trip_stops += 1
            total_cost += float(item["cost"])
            total_quality += match_of.get(place["id"], score(place, profile, category_map))
            leg = item["travel_from_prev"]
            total_walking += int(leg.get("walk_minutes", 0))
            if leg["mode"] != "none":
                estimated_travel = True
            if item["confidence"] == "inferred":
                estimated_hours += 1
            elif item["confidence"] != "known":
                unknown_hours += 1
            if item.get("cost_confidence") == "inferred":
                estimated_costs += 1
            elif item.get("cost_confidence") != "known":
                unknown_costs += 1

    for day_index, day in enumerate(dates):
        if day in kept:
            day_out = {"date": day, "items": kept[day]}
            if weather.get(day):
                day_out["weather"] = weather[day]
            if day in day_limits:
                day_out["max_stops"] = day_limits[day]
            days_out.append(day_out)
            continue

        rainy_today = bool((weather.get(day) or {}).get("rainy"))
        # A dry day still to come in this trip, where an outdoor must-see can wait for.
        dry_day_ahead = any(
            not (weather.get(later) or {}).get("rainy") for later in dates[day_index + 1 :]
        )
        cursor = day_start
        previous = None
        active_used = 0
        items = []
        interests_today: Counter = Counter()
        meals_today: set[str] = set()

        stop_limit = min(MAX_STOPS_PER_DAY, day_limits.get(day, MAX_STOPS_PER_DAY))
        # The stops asked for on this day, when it has a limit.
        wanted = (
            {pid for pid, on in must_visit_on.items() if on == day and pid not in rejected}
            if day in day_limits
            else set()
        )

        while len(items) < stop_limit:
            options = []
            # Nothing new once every place left on the day is needed for a wanted stop.
            waiting_for = wanted - used
            only_wanted = len(waiting_for) >= stop_limit - len(items)

            for place in candidates:
                if place["id"] in used:
                    continue

                if only_wanted and place["id"] not in waiting_for:
                    continue

                # A picked place asked for on a later day waits for that day.
                wanted_day = must_visit_on.get(place["id"])
                if wanted_day and day < wanted_day:
                    continue

                quality = quality_of[place["id"]]
                cost = float(place["cost"]["amount"])

                if not budget_allows(
                    budget - total_cost, cost
                ):
                    continue

                travel, mode, estimated = travel_between(
                    previous,
                    place,
                    walking_limit,
                    travel_matrix,
                )

                if travel < 0:
                    continue

                duration = int(
                    place["typical_duration_minutes"]
                )

                if active_used + travel + duration > active_minutes:
                    continue

                is_meal = bool(place.get("categories")) and set(
                    place["categories"]
                ) <= MEAL_CATEGORIES

                visit = visit_in_windows(
                    place,
                    day,
                    max(cursor + travel, DINNER_FROM)
                    if place["id"] in evening
                    else cursor + travel,
                    duration,
                    day_end,
                )

                if visit is None:
                    continue

                start, confidence = visit

                # Daytime stops leave the evening's share of the active time free.
                if start < EVENING_START and (
                    active_used + travel + duration > daytime_minutes
                ):
                    continue

                meal = ("lunch" if start < DINNER_FROM else "dinner") if is_meal else None
                if meal in meals_today:
                    continue

                # Prefer high quality, verified hours, a balanced mix of interests,
                # shorter transit and less waiting.
                waiting = start - (cursor + travel)
                serves, mix_penalty = mix_choice(place["id"], interests_today)
                if meal:
                    mix_penalty = -MEAL_BONUS
                # An outdoor must-see waits for a dry day when one is still to come. When none
                # is, it goes in anyway (the rain penalty below still puts indoor stops first,
                # and the plan says to take an umbrella), rather than being left out.
                must_see_now = place["id"] in famous and not (
                    rainy_today and is_outdoor(place) and dry_day_ahead
                )
                utility = (
                    (MUST_SEE_BASE + MUST_SEE_QUALITY_SHARE * quality if must_see_now else quality)
                    - mix_penalty
                    - HOURS_PENALTY.get(confidence, HOURS_PENALTY["unknown"])
                    - 0.0005 * travel
                    - 0.0002 * waiting
                    - (RAIN_OUTDOOR_PENALTY if rainy_today and is_outdoor(place) else 0.0)
                    + (MUST_VISIT_BONUS if place["id"] in must_visit else 0.0)
                    + (STAY_BONUS if place["id"] in stay else 0.0)
                )

                options.append((
                    utility,
                    quality,
                    place,
                    start,
                    duration,
                    cost,
                    travel,
                    mode,
                    confidence,
                    estimated,
                    serves,
                    meal,
                    waiting,
                ))

            if not options:
                break

            # Fill the hours in front of us first; jump ahead to an evening-only place
            # only when nothing that starts soon still fits.
            soon = [o for o in options if o[-1] <= MAX_PREFERRED_WAIT]
            chosen = max(soon or options, key=lambda o: o[0])

            (
                _utility,
                quality,
                place,
                start,
                duration,
                cost,
                travel,
                mode,
                confidence,
                estimated,
                serves,
                meal,
                _waiting,
            ) = chosen

            # Walking in this move: all of a walk, and the walk to and from the stop of a
            # transit ride (the Data team's legs carry it as walk_minutes).
            leg = (travel_matrix or {}).get((previous["id"], place["id"]), {}) if previous else {}
            if mode == "walk":
                walked = travel
            elif mode == "transit":
                walked = round(leg.get("walk_minutes", 0))
            else:
                walked = 0

            item = {
                "place_id": place["id"],
                "name": place["name"],
                # Where the stop is, for the day map (and "open in Maps" links).
                "lat": place["lat"],
                "lon": place["lon"],
                "start": to_hhmm(start),
                "end": to_hhmm(start + duration),
                "travel_from_prev": {
                    "minutes": travel,
                    "mode": mode,
                    "walk_minutes": walked,
                },
                "cost": cost,
                # known / inferred / unknown, so the website can show "Free",
                # "≈ ₹700" (estimated) or "Price unknown" instead of 0.00.
                "cost_confidence": place["cost"]["confidence"],
                "reason": recommendation_reason(
                    place, profile, category_map
                ),
                "confidence": confidence,
                **_open_hours(place, day),
            }
            item["reasons"] = stop_reasons(
                item,
                budget_applies=budget_applies,
                indoor_in_rain=rainy_today and not is_outdoor(place),
                meal=meal,
                must_see=place["id"] in famous,
                picked=place["id"] in must_visit,
            )
            items.append(item)

            used.add(place["id"])
            interests_today[serves] += 1
            if meal:
                meals_today.add(meal)
            trip_counts[serves] += 1
            trip_stops += 1
            previous = place
            cursor = start + duration + rest
            active_used += travel + duration + rest
            total_cost += cost
            total_quality += match_of[place["id"]]

            total_walking += walked

            if estimated:
                estimated_travel = True

            if confidence == "inferred":
                estimated_hours += 1
            elif confidence != "known":
                unknown_hours += 1

            cost_confidence = place["cost"].get("confidence")
            if cost_confidence == "inferred":
                estimated_costs += 1
            elif cost_confidence != "known":
                unknown_costs += 1

        day_out = {"date": day, "items": items}
        if weather.get(day):
            day_out["weather"] = weather[day]
        if day in day_limits:
            day_out["max_stops"] = day_limits[day]
        days_out.append(day_out)

    placed = sum(len(day["items"]) for day in days_out)

    # An empty day looks like a mistake unless the plan says why (a trip with no stops at all
    # has its own warning below).
    empty = [n for n, day in enumerate(days_out, start=1) if not day["items"]]
    if placed and empty:
        warnings.append(
            _empty_days_note(
                empty,
                placed,
                destination["name"],
                places_left=any(place["id"] not in used for place in candidates),
            )
        )

    # Say plainly when a place the traveler picked could not go in.
    names = {place["id"]: place["name"] for place in places}
    missing = [pid for pid in must_visit if pid not in used and pid in names]
    if missing:
        listed = ", ".join(names[pid] for pid in missing)
        warnings.append(
            f"Couldn't fit {listed} into this trip: it is closed, too far, over budget or "
            f"there is no free time when it is open."
        )

    # A stop the traveler kept that had to make room for the place they picked.
    pushed_out = sorted(pid for pid in stay if pid not in used and pid in names)
    if pushed_out:
        listed = ", ".join(names[pid] for pid in pushed_out)
        warnings.append(
            f"To make room for the place you picked, {listed} no longer fits that day."
            if must_visit
            else f"{listed} no longer fits that day."
        )

    if estimated_travel:
        warnings.append(
            "Some travel times are estimates; "
            "verify routes before traveling."
        )

    # Usual hours for that kind of place (Data team's estimate when OpenStreetMap has none)
    # are named as estimates, like "≈" prices, not as unverified.
    if estimated_hours:
        warnings.append(
            f"Opening hours are estimated for {estimated_hours} scheduled place(s) "
            f"(usual hours for that kind of place); check before you go."
        )

    if unknown_hours:
        warnings.append(
            f"Opening hours are unverified for "
            f"{unknown_hours} scheduled place(s)."
        )

    # Typical prices (Data team's estimate when OpenStreetMap has none) are labelled
    # separately from prices nobody knows, matching the website's "≈" and "Price unknown".
    if estimated_costs:
        warnings.append(
            f"Prices for {estimated_costs} scheduled place(s) are typical estimates "
            f"(shown with ≈); check before you go."
        )

    if unknown_costs:
        warnings.append(
            f"Costs are unverified for "
            f"{unknown_costs} scheduled place(s)."
        )

    dietary = [d for d in profile.get("dietary", []) if d]
    if dietary and placed:
        warnings.append(
            f"Dietary needs ({', '.join(dietary)}) can't be checked yet: our place data "
            f"has no menu information, so please check restaurants yourself."
        )

    # Rain: say which days preferred indoor stops, and name any outdoor stop still on one.
    # It never claims a stop "moved": with no dry day in the trip, nothing could.
    for d in days_out:
        if not (d.get("weather") or {}).get("rainy"):
            continue
        by_id = {p["id"]: p for p in places}
        still_out = [i["name"] for i in d["items"]
                     if i["place_id"] in by_id and is_outdoor(by_id[i["place_id"]])]
        when = date.fromisoformat(d["date"])
        note = (f"Rain is likely on {when:%a}, {when:%b} {when.day}, so indoor stops were "
                "preferred that day")
        if still_out:
            outdoor = ", ".join(still_out)
            verb = "is" if len(still_out) == 1 else "are"
            note += f"; {outdoor} {verb} outdoors, so take an umbrella or swap it"
        warnings.append(note + ".")

    accessibility = [a for a in profile.get("accessibility", []) if a]
    if accessibility and placed:
        warnings.append(
            f"Accessibility needs ({', '.join(accessibility)}) can't be checked yet: "
            f"please confirm access with each place."
        )

    if not budget_applies:
        warnings.append(
            f"Your budget is in {budget_currency} but prices here are in {currency}, "
            f"so the budget was not applied (no currency conversion yet)."
        )

    if skipped_currency:
        warnings.append(
            f"{skipped_currency} place(s) were skipped because their prices "
            f"are not in {currency}."
        )

    if not placed:
        warnings.append(
            "No attractions fit the selected "
            "dates, budget and travel constraints."
        )

    if placed < len(places):
        warnings.append(
            "Some attractions were omitted because "
            "of preferences or scheduling constraints."
        )

    # Average preference quality of selected visits.
    itinerary_score = (
        round(total_quality / placed, 4)
        if placed else 0.0
    )

    normalized_destination = {
        "name": destination["name"],
        "lat": float(destination["lat"]),
        "lon": float(destination["lon"]),
    }

    if destination.get("country"):
        normalized_destination["country"] = (
            destination["country"]
        )

    return {
        "trip_id": trip_id or str(uuid.uuid4()),
        "destination": normalized_destination,
        "start_date": dates[0],
        "end_date": dates[-1],
        "days": days_out,
        "totals": {
            "cost": round(total_cost, 2),
            "currency": currency,
            "walking_minutes": total_walking,
        },
        "warnings": warnings,
        "score": itinerary_score,
    }


def route_with_reasons(
    itinerary: dict[str, Any],
    places_by_id: dict[str, dict[str, Any]],
    profile: dict[str, Any],
    table: Any = None,
) -> dict[str, Any]:
    """optimizer.routing.route_itinerary, then the hours reason of every re-timed day
    rebuilt so "Open until ..." matches the routed times. `table` is for tests."""
    from optimizer.routing import route_itinerary

    before = [day["items"] for day in itinerary["days"]]
    route_itinerary(itinerary, places_by_id, profile, table=table)
    # Routing replaces a re-timed day's items with new ones (and leaves the old ones as
    # they were), so a day whose list is new is one whose times may have changed.
    for old_items, day in zip(before, itinerary["days"], strict=True):
        if day["items"] is not old_items:
            for old, new in zip(old_items, day["items"], strict=True):
                _refresh_hours_reason(old, new)
    return itinerary


def plan_itinerary(
    profile: dict[str, Any],
    destination: dict[str, Any],
    start_date: str,
    end_date: str,
    city: str | None = None,
    trip_id: str | None = None,
    must_visit_on: dict[str, str] | None = None,
    keep_days: dict[str, list[dict[str, Any]]] | None = None,
    day_limits: dict[str, int] | None = None,
    evening: list[str] | None = None,
) -> dict[str, Any]:
    """Adapter used by the FastAPI endpoints (same signature as the old stub).

    Places come from the city named in `destination` (or from `city` when given), through
    the Data team's catalog: a committed snapshot, the sample fixtures, or a live
    OpenStreetMap fetch. Raises ingest.catalog.CityNotAvailable when there is no data for
    that city (the API answers 422) and CityFetchFailed when OpenStreetMap is unreachable
    (503). Pass `trip_id` when re-planning.
    """
    from api.contracts import load_categories
    from ingest.catalog import description_of, load_city, travel_legs, trip_weather
    from ranker.model import get_scorer

    # No silent default: a request without a city name is refused, never planned in Lisbon.
    city_data = load_city(city or destination.get("name") or destination.get("city"))
    categories = load_categories()["categories"]
    walking_limit = int(profile["max_walk_minutes"])

    # The city's real name and its country, not however the traveler typed it.
    dest = {
        "name": ", ".join(filter(None, [city_data.name, city_data.country_name])),
        "lat": float(destination.get("lat", city_data.destination["lat"])),
        "lon": float(destination.get("lon", city_data.destination["lon"])),
    }
    country = destination.get("country") or city_data.destination.get("country")
    if country:
        dest["country"] = country

    # None means the forecast services could not be reached (not just a trip too far away).
    forecast = trip_weather(dest["lat"], dest["lon"], start_date, end_date)

    itinerary = schedule(
        places=city_data.places,
        profile=profile,
        dates=date_range(start_date, end_date),
        # Travel times between the candidates, from the Data team's travel model.
        travel_matrix=lambda candidates: travel_legs(candidates, walking_limit),
        category_map=categories,
        destination=dest,
        trip_id=trip_id,
        # The trained ranker orders the places when its model file exists
        # (models/ranker.txt); otherwise get_scorer() is None and the rule score is used.
        scorer=get_scorer(),
        # The forecast for the trip days, when it reaches that far (about 16 days).
        weather=forecast,
        must_visit_on=must_visit_on,
        # Days the traveler did not touch stay exactly as they were.
        keep_days=keep_days,
        day_limits=day_limits,
        evening=evening,
    )

    # Real walking times for the legs the plan uses (OSRM, one request per day). A day keeps
    # its estimates when routing is unavailable or a stop would no longer fit (TS-09).
    route_with_reasons(itinerary, {place["id"]: place for place in city_data.places}, profile)

    # What each stop is, from the Data team: a Wikipedia intro for famous places, a line
    # from OpenStreetMap for the rest. Cities saved before descriptions existed have none.
    for day in itinerary["days"]:
        for item in day["items"]:
            about = description_of(item["place_id"])
            if about:
                item["description"] = about["text"]
                item["description_source"] = about["source"]
                if about.get("website"):
                    item["website"] = about["website"]

    if forecast is None:
        itinerary["warnings"].append(
            "The weather forecast could not be loaded right now, so these days are planned "
            "without it."
        )

    if city_data.source == "fixture":
        itinerary["warnings"].append(
            f"Places for {city_data.name} come from the hand-made sample file, not live data."
        )

    return itinerary
