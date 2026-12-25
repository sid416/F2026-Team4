
"""Automated tests for the itinerary scheduler."""

from copy import deepcopy

import pytest

from api.contracts import validate
from optimizer.constraints import daily_active_minutes, to_minutes
from optimizer.scheduler import is_not_a_sight, schedule

HOURS = {
    day: [["09:00", "18:00"]]
    for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
}
HOURS["confidence"] = "known"


def make_place(
    place_id,
    cost=10,
    duration=60,
    hours=None,
):
    return {
        "id": place_id,
        "name": f"Place {place_id}",
        "lat": 38.72,
        "lon": -9.14,
        "categories": ["museum"],
        "typical_duration_minutes": duration,
        "cost": {
            "amount": cost,
            "currency": "EUR",
            "confidence": "known",
        },
        "hours": deepcopy(hours or HOURS),
        "rating": 4.5,
        "popularity": 0.8,
        "source": "fixture",
    }


PROFILE = {
    "interests": {"history": 1.0},
    "pace": 0.5,
    "max_walk_minutes": 20,
    "daily_active_hours": 6,
    "day_start": "09:00",
    "day_end": "18:00",
    "budget": {
        "total": 100,
        "currency": "EUR",
    },
}

DESTINATION = {
    "name": "Lisbon",
    "lat": 38.7223,
    "lon": -9.1393,
    "country": "Portugal",
}

CATEGORIES = {"museum": ["history"]}


def run(places, profile=None, dates=None, matrix=None):
    return schedule(
        places=places,
        profile=profile or PROFILE,
        dates=dates or ["2026-10-19"],
        travel_matrix=matrix,
        category_map=CATEGORIES,
        destination=DESTINATION,
    )


def test_itinerary_contract():
    result = run([make_place("museum-1")])
    assert validate("itinerary", result) == []


def test_budget_is_enforced():
    profile = deepcopy(PROFILE)
    profile["budget"]["total"] = 15

    result = run(
        [make_place("a", cost=10),
         make_place("b", cost=10)],
        profile,
    )

    assert result["totals"]["cost"] <= 15


def test_closed_places_are_excluded():
    closed = deepcopy(HOURS)
    closed["mon"] = None

    result = run([
        make_place("closed", hours=closed)
    ])

    assert not result["days"][0]["items"]


def test_opening_hours_are_respected():
    late = deepcopy(HOURS)
    late["mon"] = [["12:00", "14:00"]]

    result = run([
        make_place("late", hours=late)
    ])

    item = result["days"][0]["items"][0]
    assert item["start"] >= "12:00"
    assert item["end"] <= "14:00"


def test_no_duplicate_attractions():
    result = run(
        [make_place("a"), make_place("b")],
        dates=["2026-10-19", "2026-10-20"],
    )

    ids = [
        item["place_id"]
        for day in result["days"]
        for item in day["items"]
    ]

    assert len(ids) == len(set(ids))


def test_avoided_place_not_selected():
    profile = deepcopy(PROFILE)
    profile["avoid"] = ["a"]

    result = run(
        [make_place("a"), make_place("b")],
        profile,
    )

    ids = [
        item["place_id"]
        for day in result["days"]
        for item in day["items"]
    ]

    assert "a" not in ids


def test_walking_limit():
    profile = deepcopy(PROFILE)
    profile["max_walk_minutes"] = 10

    matrix = {
        ("a", "b"): {
            "minutes": 45,
            "mode": "walk",
        },
        ("b", "a"): {
            "minutes": 45,
            "mode": "walk",
        },
    }

    result = run(
        [make_place("a"), make_place("b")],
        profile,
        matrix=matrix,
    )

    assert len(result["days"][0]["items"]) == 1


def test_multi_day_schedule():
    result = run(
        [make_place(str(i)) for i in range(8)],
        dates=["2026-10-19", "2026-10-20"],
    )

    assert len(result["days"]) == 2
    assert result["start_date"] == "2026-10-19"
    assert result["end_date"] == "2026-10-20"


def _ids(result):
    return [
        item["place_id"]
        for day in result["days"]
        for item in day["items"]
    ]


def test_rejected_place_not_selected():
    profile = deepcopy(PROFILE)
    profile["feedback"] = {"accepted": [], "rejected": ["a"]}

    result = run(
        [make_place("a"), make_place("b")],
        profile,
    )

    assert "a" not in _ids(result)
    assert "b" in _ids(result)


def test_trip_id_is_kept_when_replanning():
    result = schedule(
        places=[make_place("a")],
        profile=PROFILE,
        dates=["2026-10-19"],
        category_map=CATEGORIES,
        destination=DESTINATION,
        trip_id="trip-123",
    )

    assert result["trip_id"] == "trip-123"


def test_strongest_interest_wins():
    # A traveler who loves food should get the cafe before a palace that matches
    # two weaker interests.
    profile = deepcopy(PROFILE)
    profile["interests"] = {"food": 0.9, "history": 0.4, "architecture": 0.4}

    cafe = make_place("cafe")
    cafe["categories"] = ["cafe"]
    palace = make_place("palace")
    palace["categories"] = ["palace"]

    result = schedule(
        places=[palace, cafe],
        profile=profile,
        dates=["2026-10-19"],
        category_map={
            "cafe": ["food"],
            "palace": ["history", "architecture"],
        },
        destination=DESTINATION,
    )

    assert _ids(result)[0] == "cafe"


def test_place_matching_no_interest_is_skipped():
    unrelated = make_place("bar")
    unrelated["categories"] = ["bar"]

    result = run([unrelated, make_place("museum")])

    assert _ids(result) == ["museum"]


def test_verified_hours_preferred_over_inferred():
    inferred = deepcopy(HOURS)
    inferred["confidence"] = "inferred"

    result = run([
        make_place("guess", hours=inferred),
        make_place("verified"),
    ])

    assert _ids(result)[0] == "verified"
    assert result["days"][0]["items"][0]["confidence"] == "known"


def test_stray_currency_is_skipped_and_warned():
    dollars = make_place("usd")
    dollars["cost"]["currency"] = "USD"

    result = run([dollars, make_place("eur"), make_place("eur-2")])

    assert "usd" not in _ids(result)
    assert any("not in EUR" in warning for warning in result["warnings"])


def test_city_currency_is_used_when_budget_differs():
    # A budget typed in USD for a city priced in EUR: plan anyway, total in EUR,
    # and say the budget could not be applied instead of returning an empty trip.
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 1, "currency": "USD"}

    result = run([make_place("a", cost=50), make_place("b", cost=50)], profile)

    assert len(_ids(result)) == 2
    assert result["totals"]["currency"] == "EUR"
    assert any("budget was not applied" in w for w in result["warnings"])


def test_items_carry_the_cost_confidence():
    estimated = make_place("estimated", cost=12)
    estimated["cost"]["confidence"] = "inferred"

    result = run([make_place("known"), estimated])

    by_id = {i["place_id"]: i for i in result["days"][0]["items"]}
    assert by_id["known"]["cost_confidence"] == "known"
    assert by_id["estimated"]["cost_confidence"] == "inferred"


def test_estimated_prices_get_their_own_warning():
    estimated = make_place("estimated", cost=12)
    estimated["cost"]["confidence"] = "inferred"
    unknown = make_place("unknown")
    unknown["cost"]["confidence"] = "unknown"

    warnings = run([make_place("known"), estimated, unknown])["warnings"]

    assert any("1 scheduled place(s) are typical estimates" in w for w in warnings)
    assert any("Costs are unverified for 1 scheduled place(s)" in w for w in warnings)


def test_items_carry_the_place_name():
    result = run([make_place("museum-1")])

    assert result["days"][0]["items"][0]["name"] == "Place museum-1"


def test_travel_matrix_can_be_built_for_the_candidates():
    seen = []

    def legs(candidates):
        seen.extend(place["id"] for place in candidates)
        return {
            ("a", "b"): {"minutes": 7, "mode": "walk"},
            ("b", "a"): {"minutes": 7, "mode": "walk"},
        }

    result = run([make_place("a"), make_place("b")], matrix=legs)

    assert sorted(seen) == ["a", "b"]
    second = result["days"][0]["items"][1]["travel_from_prev"]
    assert second == {"minutes": 7, "mode": "walk", "walk_minutes": 7}


def test_a_transit_ride_counts_the_walk_to_and_from_the_stop():
    legs = {
        ("a", "b"): {"minutes": 19, "mode": "transit", "walk_minutes": 6},
        ("b", "a"): {"minutes": 19, "mode": "transit", "walk_minutes": 6},
    }
    result = run([make_place("a"), make_place("b")], matrix=legs)

    assert result["days"][0]["items"][1]["travel_from_prev"]["walk_minutes"] == 6
    assert result["totals"]["walking_minutes"] == 6, "not 0 just because it was a ride"


# ---- weather (US-11: what if it rains?) ---------------------------------------------------

RAIN = {"summary": "Rain likely", "rainy": True, "rain_probability": 85,
        "temp_max_c": 15.1, "temp_min_c": 11.3}
DRY = {"summary": "Sunny", "rainy": False, "rain_probability": 5,
       "temp_max_c": 19.0, "temp_min_c": 12.0}


def _fort_and_museum():
    fort = make_place("fort", duration=300)
    fort["categories"] = ["landmark"]  # outdoors
    fort["popularity"] = 1.0
    museum = make_place("museum", duration=300)
    museum["popularity"] = 0.5
    return [fort, museum]


def _plan(weather):
    return schedule(
        places=_fort_and_museum(), profile=PROFILE, dates=["2026-10-19", "2026-10-20"],
        category_map={"museum": ["history"], "landmark": ["history"]},
        destination=DESTINATION, weather=weather,
    )


def _first_stops(result):
    return [day["items"][0]["place_id"] for day in result["days"]]


def test_an_outdoor_stop_moves_off_a_rainy_day():
    assert _first_stops(_plan(None)) == ["fort", "museum"], "the fort is better on a dry trip"

    result = _plan({"2026-10-19": RAIN, "2026-10-20": DRY})

    assert _first_stops(result) == ["museum", "fort"], "museum on the rainy day, fort when dry"
    assert result["days"][0]["weather"] == RAIN and result["days"][1]["weather"] == DRY
    assert any("Rain is likely on Mon, Oct 19, so indoor stops were preferred that day" in w
               for w in result["warnings"])
    assert not any("moved" in w for w in result["warnings"]), "never claims a stop moved"
    assert validate("itinerary", result) == []


def test_an_outdoor_stop_that_must_stay_on_a_rainy_day_is_named():
    result = _plan({"2026-10-19": RAIN, "2026-10-20": RAIN})

    assert any("Place fort is outdoors, so take an umbrella" in w for w in result["warnings"])


def test_no_forecast_plans_as_before():
    result = _plan({})

    assert _first_stops(result) == ["fort", "museum"]
    assert all("weather" not in day for day in result["days"])


# ---- interests, time of day, day length -----------------------------------------------

ALL_DAY = {day: [["08:00", "23:30"]] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
ALL_DAY["confidence"] = "known"

LONG_DAY = {
    **PROFILE,
    "day_start": "09:00",
    "day_end": "22:30",
    "daily_active_hours": 9,
    "budget": {"total": 1000, "currency": "EUR"},
}

MAP = {
    "museum": ["history", "art"],
    "church": ["history", "architecture"],
    "gallery": ["art"],
    "restaurant": ["food"],
    "cafe": ["food"],
    "bar": ["nightlife"],
    "park": ["nature"],
    "landmark": ["history", "architecture"],
    "neighborhood": ["architecture", "history"],
}


def place_of(place_id, category, duration=60):
    place = make_place(place_id, cost=0, duration=duration, hours=ALL_DAY)
    place["categories"] = [category]
    return place


def plan(places, interests, **overrides):
    profile = deepcopy(LONG_DAY)
    profile["interests"] = interests
    profile.update(overrides)
    return schedule(
        places=places,
        profile=profile,
        dates=["2026-10-19"],
        category_map=MAP,
        destination=DESTINATION,
    )


def _items(result):
    return [item for day in result["days"] for item in day["items"]]


def test_reason_lists_every_matched_interest():
    result = plan([place_of("church", "church")], {"history": 0.8, "architecture": 0.7})

    reason = _items(result)[0]["reason"]
    assert "history" in reason and "architecture" in reason


def test_bars_only_in_the_evening():
    places = [place_of("bar", "bar")] + [place_of(f"park-{i}", "park") for i in range(3)]

    result = plan(places, {"nightlife": 1.0, "nature": 0.5})

    bar = next(i for i in _items(result) if i["place_id"] == "bar")
    assert bar["start"] >= "18:00"


def test_lunch_and_dinner_at_meal_times():
    places = [place_of(f"r{i}", "restaurant", 75) for i in range(4)]
    places += [place_of(f"m{i}", "museum", 90) for i in range(6)]

    result = plan(places, {"food": 0.8, "history": 0.8, "art": 0.5})

    meals = [i for i in _items(result) if i["place_id"].startswith("r")]
    assert len(meals) == 2
    lunch, dinner = sorted(meal["start"] for meal in meals)
    assert "12:00" <= lunch <= "14:30"
    assert "19:00" <= dinner <= "21:30"


def test_day_is_filled_by_time_not_a_fixed_stop_count():
    places = [place_of(f"p{i}", "park", 45) for i in range(12)]

    result = plan(places, {"nature": 1.0}, pace=1.0)

    # The old rule capped a packed day at 6 stops; 9 active hours fit more.
    assert len(_items(result)) > 6


def test_relaxed_pace_gets_more_breathing_room():
    places = [place_of(f"p{i}", "park", 45) for i in range(12)]

    packed = plan(places, {"nature": 1.0}, pace=1.0)
    relaxed = plan(places, {"nature": 1.0}, pace=0.0)

    assert len(_items(relaxed)) < len(_items(packed))


def test_interest_mix_follows_the_weights():
    # Art weighs twice as much as nature: art gets more stops, but nature still gets some.
    places = [place_of(f"g{i}", "gallery", 45) for i in range(10)]
    places += [place_of(f"p{i}", "park", 45) for i in range(10)]

    result = plan(places, {"art": 1.0, "nature": 0.5}, pace=1.0)

    ids = [i["place_id"] for i in _items(result)]
    art = sum(pid.startswith("g") for pid in ids)
    nature = sum(pid.startswith("p") for pid in ids)
    assert nature >= 1
    assert art > nature


# ---- trained ranker, honest warnings -------------------------------------------------


def ranked_plan(places, scorer, **overrides):
    profile = deepcopy(LONG_DAY)
    profile["interests"] = {"nature": 1.0}
    profile.update(overrides)
    return schedule(
        places=places,
        profile=profile,
        dates=["2026-10-19"],
        category_map=MAP,
        destination=DESTINATION,
        scorer=scorer,
    )


def test_trained_ranker_decides_the_order():
    # Same rule score for both parks; the ranker prefers park-b, so it goes first.
    places = [place_of("park-a", "park"), place_of("park-b", "park")]

    result = ranked_plan(places, lambda place, profile: 1.0 if place["id"] == "park-b" else 0.0)

    assert _ids(result)[0] == "park-b"


def test_without_a_ranker_the_rule_score_decides():
    places = [place_of("park-a", "park"), place_of("park-b", "park")]

    assert len(_ids(ranked_plan(places, None))) == 2


def test_match_score_stays_on_the_interest_scale_with_a_ranker():
    places = [place_of(f"p{i}", "park") for i in range(4)]

    without = ranked_plan(places, None)
    with_ranker = ranked_plan(places, lambda place, profile: -5.0 + int(place["id"][1:]))

    assert 0.0 < with_ranker["score"] <= 1.0
    assert with_ranker["score"] == without["score"]


def test_dietary_needs_are_flagged_not_silently_ignored():
    result = ranked_plan([place_of("park-a", "park")], None, dietary=["vegetarian"])

    assert any("vegetarian" in warning for warning in result["warnings"])


def test_each_stop_says_when_it_opens_and_closes():
    result = run([make_place("museum-1")])
    item = result["days"][0]["items"][0]

    assert item["open_hours"] == [["09:00", "18:00"]]
    assert validate("itinerary", result) == []


def test_estimated_hours_are_followed_too():
    """A place shown as "Open 2:00 PM - 6:00 PM (estimated)" is not planned at 9 AM."""
    afternoon = {day: [["14:00", "18:00"]] for day in ("mon", "tue", "wed", "thu", "fri",
                                                         "sat", "sun")}
    afternoon["confidence"] = "inferred"
    result = run([make_place("museum-1", hours=afternoon)])
    item = result["days"][0]["items"][0]

    assert item["start"] >= "14:00"
    assert item["open_hours"] == [["14:00", "18:00"]]


def test_each_stop_says_where_it_is_for_the_day_map():
    result = run([make_place("museum-1")])
    item = result["days"][0]["items"][0]

    assert (item["lat"], item["lon"]) == (38.72, -9.14)
    assert validate("itinerary", result) == []


# ---- places the traveler picked (swap a stop, add a place) ------------------------------


def picked_plan(places, accepted, dates=None, must_visit_on=None, **overrides):
    profile = deepcopy(PROFILE)
    profile["feedback"] = {"accepted": accepted, "rejected": []}
    profile.update(overrides)
    return schedule(
        places=places,
        profile=profile,
        dates=dates or ["2026-10-19"],
        category_map=CATEGORIES,
        destination=DESTINATION,
        must_visit_on=must_visit_on,
    )


def test_a_picked_place_is_scheduled_even_when_others_score_higher():
    # Room for 2 one-hour stops; the picked one would lose to the others on score alone.
    places = [make_place(f"m{i}") for i in range(4)]
    picked = make_place("picked")
    picked["rating"] = 1.0
    picked["popularity"] = 0.0

    result = picked_plan(places + [picked], ["picked"], daily_active_hours=2)

    assert "picked" in _ids(result)


def test_a_picked_place_matching_no_interest_is_still_scheduled():
    park = make_place("park")
    park["categories"] = ["park"]  # not in CATEGORIES, so it matches no interest

    result = picked_plan([make_place("museum"), park], ["park"])

    assert "park" in _ids(result)
    assert validate("itinerary", result) == []


def test_a_picked_place_goes_on_the_day_it_replaces():
    places = [make_place(f"m{i}") for i in range(6)] + [make_place("picked")]

    result = picked_plan(
        places,
        ["picked"],
        dates=["2026-10-19", "2026-10-20"],
        must_visit_on={"picked": "2026-10-20"},
    )

    by_day = {d["date"]: [i["place_id"] for i in d["items"]] for d in result["days"]}
    assert "picked" in by_day["2026-10-20"]
    assert "picked" not in by_day["2026-10-19"]


def test_a_picked_place_never_breaks_opening_hours_and_is_named():
    closed = {day: [] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    closed["confidence"] = "known"
    picked = make_place("picked", hours=closed)

    result = picked_plan([make_place("museum"), picked], ["picked"])

    assert "picked" not in _ids(result)
    assert any("Couldn't fit Place picked" in w for w in result["warnings"])


def test_a_picked_place_that_was_later_rejected_stays_out():
    profile = deepcopy(PROFILE)
    profile["feedback"] = {"accepted": ["museum-b"], "rejected": ["museum-b"]}

    result = run([make_place("museum-a"), make_place("museum-b")], profile=profile)

    assert "museum-b" not in _ids(result)
    assert not any("Couldn't fit" in w for w in result["warnings"])


# ---- places that are not sights --------------------------------------------------------


def named(place_id, name, category="landmark"):
    place = place_of(place_id, category)
    place["name"] = name
    return place


def test_a_working_jail_or_hospital_is_never_scheduled():
    # Chanchalguda Central Jail is tagged as a landmark, so it matches architecture.
    places = [
        named("jail", "Chanchalguda Central Jail"),
        named("hospital", "Singapore General Hospital", "neighborhood"),
        named("fort", "Golconda Fort"),
    ]

    # Even a ranker that rates the jail highest cannot put it in the plan.
    result = ranked_plan(
        places,
        lambda place, profile: 1.0 if place["id"] == "jail" else 0.5,
        interests={"architecture": 1.0},
    )

    assert _ids(result) == ["fort"]


def test_a_prison_museum_or_memorial_is_still_a_sight():
    assert not is_not_a_sight(named("a", "Cellular Jail National Memorial"))
    assert not is_not_a_sight(named("b", "Alcatraz Prison", "museum"))
    assert not is_not_a_sight(named("c", "High Court of Telangana", "monument"))
    assert is_not_a_sight(named("d", "Muslim Graveyard"))
    assert is_not_a_sight(named("e", "Panjagutta Police Station"))


# ---- re-plan only the days that changed --------------------------------------------------


DAYS = ["2026-10-19", "2026-10-20", "2026-10-21"]


def three_day_trip(profile=None):
    if profile is None:
        profile = deepcopy(PROFILE)
        profile["budget"] = {"total": 500, "currency": "EUR"}
    places = [make_place(f"m{i}") for i in range(20)]
    return places, schedule(places, profile, DAYS, category_map=CATEGORIES,
                            destination=DESTINATION)


def keep_all_but(itinerary, day):
    return {d["date"]: d["items"] for d in itinerary["days"] if d["date"] != day}


def test_kept_days_come_back_exactly_as_they_were():
    places, first = three_day_trip()
    removed = first["days"][1]["items"][0]["place_id"]
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 500, "currency": "EUR"}
    profile["feedback"] = {"accepted": [], "rejected": [removed]}

    again = schedule(places, profile, DAYS, category_map=CATEGORIES, destination=DESTINATION,
                     keep_days=keep_all_but(first, DAYS[1]))

    assert again["days"][0] == first["days"][0]
    assert again["days"][2] == first["days"][2]
    assert removed not in _ids(again)
    assert validate("itinerary", again) == []


def test_a_replanned_day_never_repeats_a_place_from_a_kept_day():
    places, first = three_day_trip()
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 500, "currency": "EUR"}
    profile["feedback"] = {"accepted": [], "rejected": [first["days"][1]["items"][0]["place_id"]]}

    again = schedule(places, profile, DAYS, category_map=CATEGORIES, destination=DESTINATION,
                     keep_days=keep_all_but(first, DAYS[1]))

    ids = _ids(again)
    assert len(ids) == len(set(ids))


def test_a_replanned_day_counts_the_kept_days_against_the_budget():
    places, first = three_day_trip()  # 5 stops a day at 10 each
    kept_day = first["days"][1]
    assert sum(i["cost"] for i in kept_day["items"]) == 50

    # Keep day 2 (50 spent) with a budget of 60: days 1 and 3 together may add only 10.
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 60, "currency": "EUR"}
    again = schedule(places, profile, DAYS, category_map=CATEGORIES, destination=DESTINATION,
                     keep_days={kept_day["date"]: kept_day["items"]})

    assert again["days"][1] == kept_day
    spent = sum(i["cost"] for d in again["days"] for i in d["items"])
    assert spent <= 60
    assert again["totals"]["cost"] == spent


def test_a_kept_day_holding_a_rejected_place_is_replanned():
    places, first = three_day_trip()
    removed = first["days"][2]["items"][0]["place_id"]
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 500, "currency": "EUR"}
    profile["feedback"] = {"accepted": [], "rejected": [removed]}

    # Asked to keep every day, but day 3 holds the removed place: it is re-planned anyway.
    keep = {d["date"]: d["items"] for d in first["days"]}
    again = schedule(places, profile, DAYS, category_map=CATEGORIES, destination=DESTINATION,
                     keep_days=keep)

    assert removed not in _ids(again)
    assert again["days"][0] == first["days"][0]


def test_stops_asked_for_on_a_day_stay_on_it():
    places, first = three_day_trip()
    day2 = first["days"][1]
    removed, *rest = [i["place_id"] for i in day2["items"]]
    # The kept stops are now the weakest places, so only the rule keeps them on the day.
    for place in places:
        if place["id"] in rest:
            place["rating"], place["popularity"] = 1.0, 0.0
    profile = deepcopy(PROFILE)
    profile["budget"] = {"total": 500, "currency": "EUR"}
    profile["feedback"] = {"accepted": [], "rejected": [removed]}

    again = schedule(places, profile, DAYS, category_map=CATEGORIES, destination=DESTINATION,
                     keep_days=keep_all_but(first, DAYS[1]),
                     must_visit_on={pid: DAYS[1] for pid in rest})

    assert set(rest) <= {i["place_id"] for i in again["days"][1]["items"]}
    assert removed not in _ids(again)


def test_a_stop_pushed_out_by_a_picked_place_is_named():
    # Room for one stop: the place the traveler picked wins over the stop that was there.
    places = [make_place("was-there"), make_place("picked")]
    profile = deepcopy(PROFILE)
    profile["daily_active_hours"] = 1
    profile["feedback"] = {"accepted": ["picked"], "rejected": []}

    result = schedule(places, profile, ["2026-10-19"], category_map=CATEGORIES,
                      destination=DESTINATION,
                      must_visit_on={"picked": "2026-10-19", "was-there": "2026-10-19"})

    assert _ids(result) == ["picked"]
    assert any("make room" in w and "Place was-there" in w for w in result["warnings"])


# ---- task #7: no long empty afternoon before dinner ------------------------------------


def _long_day_profile(**changes):
    profile = {**LONG_DAY, "day_start": "09:30", "day_end": "22:00", "pace": 0.5, **changes}
    if "daily_active_hours" not in changes:
        del profile["daily_active_hours"]
    return profile


@pytest.mark.parametrize(("changes", "minutes"), [
    ({"pace": 0.0}, 600),  # 80% of 12.5 hours
    ({"pace": 0.5}, 675),
    ({"pace": 1.0}, 750),  # the whole day
    ({"pace": 0.5, "daily_active_hours": 8}, 480),  # a number is always respected
    ({"pace": 0.5, "daily_active_hours": 6}, 360),
    ({"pace": 0.0, "day_end": "18:30"}, 480),  # never below 8 hours...
    ({"pace": 0.0, "day_end": "15:30"}, 360),  # ...unless the day is shorter
])
def test_active_time_follows_day_length_and_pace(changes, minutes):
    assert daily_active_minutes(_long_day_profile(**changes)) == minutes


def test_the_afternoon_is_filled_until_dinner():
    places = [place_of(f"m{i}", "museum") for i in range(12)]
    places += [place_of(f"r{i}", "restaurant", duration=75) for i in range(3)]
    result = schedule(
        places=places,
        profile=_long_day_profile(interests={"history": 1.0, "food": 1.0}),
        dates=["2026-10-19"],
        category_map=MAP,
        destination=DESTINATION,
    )

    items = _items(result)
    gaps = [
        to_minutes(after["start"]) - to_minutes(before["end"])
        for before, after in zip(items, items[1:], strict=False)
    ]
    assert any(i["start"] >= "19:00" and i["place_id"].startswith("r") for i in items)
    assert max(gaps) <= 120, "free time, travel and rest between two stops"


# ---- days with nothing on them -----------------------------------------------------------

THREE_DAYS = ["2026-10-19", "2026-10-20", "2026-10-21"]


def test_a_place_too_small_for_the_trip_says_why_days_are_empty():
    result = run([make_place("fort")], dates=THREE_DAYS)

    assert [len(day["items"]) for day in result["days"]] == [1, 0, 0]
    assert result["warnings"][0] == (
        "We only found 1 place in Lisbon that matches this trip, so nothing is planned on "
        "Days 2 and 3. A shorter trip or a bigger town nearby may work better."
    )


def test_an_empty_day_with_places_left_does_not_blame_the_town():
    # Both museums open only on Monday; the budget pays for just one of them.
    monday = {**{day: None for day in HOURS}, "mon": [["09:00", "18:00"]], "confidence": "known"}
    places = [make_place("a", cost=60, hours=monday), make_place("b", cost=60, hours=monday)]
    result = run(places, dates=THREE_DAYS[:2])

    assert [len(day["items"]) for day in result["days"]] == [1, 0]
    assert result["warnings"][0] == (
        "Nothing is planned on Day 2: the places left are closed, too far or over budget, "
        "or don't fit the hours you chose."
    )


def test_no_note_about_empty_days_when_every_day_has_a_stop():
    result = run([make_place(str(n), cost=0, duration=240) for n in range(3)], dates=THREE_DAYS)

    assert all(day["items"] for day in result["days"])
    assert not any("nothing is planned" in w.lower() for w in result["warnings"])
