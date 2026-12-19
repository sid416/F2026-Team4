"""Real walking times for the stops in a plan, from OSRM street routing (TS-09).

The scheduler plans with estimated travel times (straight line x 1.3 at 4.5 km/h; see
docs/routing-spike.md: about 2 minutes off per walkable leg). Routing every candidate pair is
far too much for a public routing server (300 places = about 90,000 legs), so the real times
are fetched afterwards, for the legs the plan actually uses: one OSRM /table request per day,
with only that day's stops (at most 10).

Each day is then re-timed with the routed walks. A day is only changed when every stop still
fits: the routed walk stays within the traveler's limit, every visit still fits its opening
hours, meal and evening windows, and the day's active time. Otherwise that day keeps its
estimates. OSRM being slow, down or answering at car speeds never stops or breaks a plan.

Transit legs stay estimates (OSRM has no timetables).

    WANDERWISE_OSRM_URL   default https://routing.openstreetmap.de/routed-foot (foot profile)
    WANDERWISE_ROUTING=0  turns routing off (the test suite does)
"""

from __future__ import annotations

import os
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import requests

from optimizer.constraints import (
    daily_active_minutes,
    rest_minutes,
    to_hhmm,
    to_minutes,
    visit_in_windows,
)
from optimizer.travel import distance_km

DEFAULT_OSRM_URL = "https://routing.openstreetmap.de/routed-foot"
TIMEOUT_SECONDS = 3

# A walk faster than this (straight-line distance / routed time) means the server is not
# using a foot profile: the docs/routing-spike.md check, applied to every answer.
MAX_PLAUSIBLE_WALK_KMH = 8.0

ESTIMATES_WARNING = "Some travel times are estimates; verify routes before traveling."
TRANSIT_ONLY_WARNING = (
    "Walking times come from street routing (OSRM); transit times are estimates, "
    "so verify them before traveling."
)

# minutes[i][j] for the given points, or None when routing is not available.
Table = Callable[[tuple[tuple[float, float], ...]], list[list[float | None]] | None]


def routing_enabled() -> bool:
    return os.environ.get("WANDERWISE_ROUTING", "1") != "0"


@lru_cache(maxsize=512)
def osrm_table(points: tuple[tuple[float, float], ...]) -> list[list[float | None]] | None:
    """Walking minutes between every pair of (lat, lon) points: one OSRM /table request.

    None when the server cannot be reached, answers with an error, or answers at speeds
    no one walks. Cached, so re-planning the same day does not ask again.
    """
    base = os.environ.get("WANDERWISE_OSRM_URL", DEFAULT_OSRM_URL).rstrip("/")
    coords = ";".join(f"{lon},{lat}" for lat, lon in points)
    try:
        resp = requests.get(
            f"{base}/table/v1/walking/{coords}",
            params={"annotations": "duration"},
            timeout=TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError):
        return None
    if data.get("code") != "Ok" or "durations" not in data:
        return None
    minutes = [[None if d is None else d / 60.0 for d in row] for row in data["durations"]]
    return minutes if _plausible_walking(points, minutes) else None


def _plausible_walking(points, minutes) -> bool:
    for i, a in enumerate(points):
        for j, b in enumerate(points):
            t = minutes[i][j]
            if i == j or not t:
                continue
            km = distance_km({"lat": a[0], "lon": a[1]}, {"lat": b[0], "lon": b[1]})
            if km / (t / 60.0) > MAX_PLAUSIBLE_WALK_KMH:
                return False
    return True


def _retime_day(
    day: dict[str, Any],
    places_by_id: dict[str, dict[str, Any]],
    routed: dict[int, int],
    walk_limit: int,
    rest: int,
    day_end: int,
    active_minutes: int,
) -> list[dict[str, Any]] | None:
    """The day's items with the routed walks, or None if any stop would no longer fit."""
    items = day["items"]
    new_items = [dict(items[0], travel_from_prev=dict(items[0]["travel_from_prev"]))]
    prev_end = to_minutes(items[0]["end"])
    used = to_minutes(items[0]["end"]) - to_minutes(items[0]["start"]) + rest
    for i in range(1, len(items)):
        item = items[i]
        leg = dict(item["travel_from_prev"])
        if i in routed:
            if routed[i] > walk_limit:
                return None
            leg["minutes"] = routed[i]
            leg["walk_minutes"] = routed[i]
        duration = to_minutes(item["end"]) - to_minutes(item["start"])
        visit = visit_in_windows(
            places_by_id[item["place_id"]], day["date"], prev_end + rest + leg["minutes"],
            duration, day_end,
        )
        if visit is None:
            return None
        start, _confidence = visit
        used += leg["minutes"] + duration + rest
        if used - rest > active_minutes:
            return None
        new_items.append(
            dict(item, start=to_hhmm(start), end=to_hhmm(start + duration), travel_from_prev=leg)
        )
        prev_end = start + duration
    return new_items


def route_itinerary(
    itinerary: dict[str, Any],
    places_by_id: dict[str, dict[str, Any]],
    profile: dict[str, Any],
    table: Table | None = None,
) -> dict[str, Any]:
    """Replace estimated walks with routed ones, day by day, where every stop still fits.

    Changes the itinerary in place and returns it. Walking totals and the travel-time
    warning are updated to match.
    """
    if table is None:
        if not routing_enabled():
            return itinerary
        table = osrm_table

    walk_limit = int(profile["max_walk_minutes"])
    rest = rest_minutes(float(profile["pace"]))
    day_end = to_minutes(profile["day_end"])
    active_minutes = daily_active_minutes(profile)

    all_walks_routed = True
    server_failed = False
    for day in itinerary["days"]:
        items = day["items"]
        walks = [i for i in range(1, len(items)) if items[i]["travel_from_prev"]["mode"] == "walk"]
        if not walks:
            continue
        # Once the server has failed, do not wait for it again on every day of the trip:
        # a routing server that is down costs one timeout per plan, not one per day.
        if server_failed:
            all_walks_routed = False
            continue
        minutes = table(tuple((float(it["lat"]), float(it["lon"])) for it in items))
        server_failed = minutes is None
        routed = {}
        if minutes is not None:
            routed = {
                i: max(1, round(minutes[i - 1][i]))
                for i in walks if minutes[i - 1][i] is not None
            }
        new_items = (
            _retime_day(day, places_by_id, routed, walk_limit, rest, day_end, active_minutes)
            if routed else None
        )
        if new_items is None or len(routed) < len(walks):
            all_walks_routed = False
        if new_items is not None:
            day["items"] = new_items

    itinerary["totals"]["walking_minutes"] = sum(
        item["travel_from_prev"].get("walk_minutes", 0)
        for day in itinerary["days"] for item in day["items"]
    )
    has_transit = any(
        item["travel_from_prev"]["mode"] == "transit"
        for day in itinerary["days"] for item in day["items"]
    )
    warnings = itinerary["warnings"]
    if all_walks_routed and ESTIMATES_WARNING in warnings:
        i = warnings.index(ESTIMATES_WARNING)
        if has_transit:
            warnings[i] = TRANSIT_ONLY_WARNING
        else:
            del warnings[i]
    return itinerary
