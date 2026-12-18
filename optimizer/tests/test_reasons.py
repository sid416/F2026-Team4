"""Task #14: the short, factual reasons next to each stop ("Open until 7:30 PM · Within
budget · One of the city's must-sees"), built from the scheduler's own data."""

from copy import deepcopy

from api.contracts import validate
from optimizer.scheduler import _refresh_hours_reason, route_with_reasons, schedule, stop_reasons
from optimizer.tests.test_scheduler import DESTINATION, MAP, PROFILE, make_place

MONDAY = "2026-10-19"
WALK_7 = {("a", "b"): {"minutes": 7, "mode": "walk"}, ("b", "a"): {"minutes": 7, "mode": "walk"}}


def hours(open_, close, confidence="known"):
    days = {d: [[open_, close]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    return {**days, "confidence": confidence}


def place(pid, category="museum", cost=10, popularity=0.3, **kwargs):
    # Popularity below 0.6 keeps a place from being one of the city's must-sees.
    p = make_place(pid, cost=cost, **kwargs)
    p["categories"] = [category]
    p["popularity"] = popularity
    return p


def run(places, interests=None, matrix=None, weather=None, **profile_changes):
    profile = deepcopy(PROFILE)
    profile["interests"] = interests or {"history": 1.0}
    profile.update(profile_changes)
    return schedule(places, profile, [MONDAY], travel_matrix=matrix,
                    category_map=MAP, destination=DESTINATION, weather=weather)


def stops(result):
    return [item for day in result["days"] for item in day["items"]]


def test_reasons_name_hours_and_budget_but_not_travel_or_interests():
    result = run([place("a"), place("b")], matrix=WALK_7)

    first, second = stops(result)
    # The stop already shows its travel and interest, so the reasons don't repeat them.
    assert second["travel_from_prev"]["minutes"] == 7
    assert first["reasons"] == ["Open until 6:00 PM", "Within budget"]
    assert second["reasons"] == ["Open until 6:00 PM", "Within budget"]
    assert validate("itinerary", result) == []


def test_estimated_hours_say_usually_and_free_places_say_free():
    result = run([place("a", cost=0, hours=hours("10:00", "19:30", "inferred"))])

    assert stops(result)[0]["reasons"][:2] == ["Usually open until 7:30 PM", "Free"]


def test_all_day_and_late_closing_hours():
    all_day = run([place("a", hours=hours("00:00", "23:59"))])
    midnight = run([place("a", hours=hours("08:00", "23:59"))])

    assert stops(all_day)[0]["reasons"][0] == "Open 24 hours"
    assert stops(midnight)[0]["reasons"][0] == "Open until midnight"


def test_the_open_window_the_visit_falls_in_is_named():
    split = {**hours("09:00", "12:00"), "mon": [["09:00", "12:00"], ["14:00", "18:00"]]}
    item = {"start": "15:00", "cost": 0, "confidence": "known",
            "open_hours": split["mon"], "travel_from_prev": {"minutes": 0, "mode": "none"}}

    assert stop_reasons(item)[0] == "Open until 6:00 PM"


def test_no_hours_reason_when_the_hours_are_unknown():
    unknown = {"confidence": "unknown"}
    result = run([place("a", hours=unknown)])

    assert not stops(result)[0]["reasons"][0].lower().startswith(("open", "usually"))


def test_must_see():
    result = run([place("church", "church", popularity=0.9)],
                 interests={"history": 0.8, "architecture": 0.9})

    assert stops(result)[0]["reasons"][-1] == "One of the city's must-sees"


def test_a_place_the_traveler_picked_says_so():
    # A park matches none of this traveler's interests: it is only in because they picked it.
    result = run([place("park", "park")], feedback={"accepted": ["park"], "rejected": []})

    assert stops(result)[0]["reasons"][-1] == "You picked this place"


def test_indoor_stop_on_a_rainy_day():
    rain = {MONDAY: {"summary": "Rain likely", "rainy": True}}
    result = run([place("a")], weather=rain)

    assert "Indoors on a rainy day" in stops(result)[0]["reasons"]


def test_meal_stop_says_lunch_time():
    lunch = place("r", "restaurant", cost=0, hours=hours("08:00", "23:00"))
    result = run([lunch], interests={"food": 1.0}, day_start="12:00", day_end="15:00")

    assert "Lunch time" in stops(result)[0]["reasons"]


def test_no_budget_reason_when_the_budget_was_not_applied():
    # Budget in dollars, prices in euros: nothing was checked against the budget.
    result = run([place("a")], budget={"total": 100, "currency": "USD"})

    assert "Within budget" not in stops(result)[0]["reasons"]


def test_routed_walks_keep_the_reasons_free_of_travel():
    result = run([place("a"), place("b")], matrix=WALK_7)
    by_id = {p["id"]: p for p in (place("a"), place("b"))}

    route_with_reasons(result, by_id, PROFILE, table=lambda points: [[0, 12], [12, 0]])

    second = stops(result)[1]
    assert second["travel_from_prev"]["minutes"] == 12
    assert second["reasons"] == ["Open until 6:00 PM", "Within budget"]


def test_retimed_stop_names_the_window_it_moved_to():
    before = {"start": "11:00", "confidence": "known",
              "open_hours": [["09:00", "12:00"], ["14:00", "18:00"]],
              "reasons": ["Open until 12:00 PM", "Within budget"]}
    after = {**before, "start": "14:00"}

    _refresh_hours_reason(before, after)

    assert after["reasons"] == ["Open until 6:00 PM", "Within budget"]


def test_reasons_stay_when_routing_is_unavailable():
    result = run([place("a"), place("b")], matrix=WALK_7)
    before = deepcopy(stops(result))

    route_with_reasons(result, {p["id"]: p for p in (place("a"), place("b"))}, PROFILE,
                       table=lambda points: None)

    assert stops(result) == before
