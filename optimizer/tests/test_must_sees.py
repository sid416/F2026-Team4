"""The must-see guarantee: a city's famous sights make it into trips that share their
interest, even when the trained ranker scores them no higher than a minor sight."""

from __future__ import annotations

from copy import deepcopy

from optimizer import scheduler
from optimizer.scheduler import must_see_eligible, must_sees, schedule

HOURS = {day: [["09:00", "18:00"]] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
HOURS["confidence"] = "known"
CATEGORIES = {
    "landmark": ["history", "architecture"],
    "museum": ["history", "art"],
    "restaurant": ["food"],
    "cafe": ["food"],
    "park": ["nature"],
}
PROFILE = {
    "interests": {"history": 1.0, "food": 0.5},
    "pace": 0.5,
    "max_walk_minutes": 20,
    "daily_active_hours": 6,
    "day_start": "09:00",
    "day_end": "18:00",
    "budget": {"total": 500, "currency": "EUR"},
    "avoid": [],
}
DESTINATION = {"name": "Rome", "lat": 41.89, "lon": 12.49, "country": "IT"}


def place(pid, popularity, *, category="landmark", lat=41.89, lon=12.49, duration=30):
    return {
        "id": pid,
        "name": pid,
        "lat": lat,
        "lon": lon,
        "categories": [category],
        "typical_duration_minutes": duration,
        "cost": {"amount": 5.0, "currency": "EUR", "confidence": "known"},
        "hours": deepcopy(HOURS),
        "rating": 4.5,
        "popularity": popularity,
        "source": "fixture",
    }


def pop(places):
    return {p["id"]: p["popularity"] for p in places}


def far_apart(n, start=0):
    """Places about 1 km apart, so the one-per-spot rule never joins them."""
    return [(41.89 + 0.01 * (i + start), 12.49) for i in range(n)]


def test_the_most_famous_sights_come_first_up_to_two_a_day():
    spots = far_apart(8)
    places = [
        place(f"p{i}", 0.95 - 0.04 * i, lat=lat, lon=lon) for i, (lat, lon) in enumerate(spots)
    ]
    ids = {p["id"] for p in places}
    assert must_sees(places, ids, pop(places), days=1) == ["p0", "p1"]
    assert must_sees(places, ids, pop(places), days=2) == ["p0", "p1", "p2", "p3"]
    assert len(must_sees(places, ids, pop(places), days=7)) == scheduler.MUST_SEE_MAX


def test_food_drink_and_shops_are_never_must_sees():
    places = [place("trattoria", 0.99, category="restaurant"), place("forum", 0.8, lat=41.95)]
    assert must_sees(places, {"trattoria", "forum"}, pop(places), days=3) == ["forum"]


def test_only_clearly_popular_places_count():
    places = [place("chapel", scheduler.MUST_SEE_MIN_POPULARITY - 0.01)]
    assert must_sees(places, {"chapel"}, pop(places), days=3) == []


def test_a_place_the_traveler_cannot_have_is_never_a_must_see():
    # Not a candidate: avoided, removed, or matching no interest the traveler kept.
    places = [place("colosseum", 0.97), place("forum", 0.83, lat=41.95)]
    assert must_sees(places, {"forum"}, pop(places), days=3) == ["forum"]


def test_one_must_see_per_spot():
    basilica = place("basilica", 0.95)
    square = place("square", 0.9, lat=41.8903)  # about 300 m away: the same visit
    museums = place("museums", 0.79, lat=41.8942)  # about 470 m away: its own visit
    places = [basilica, square, museums]
    assert must_sees(places, {p["id"] for p in places}, pop(places), 3) == ["basilica", "museums"]


def test_equally_famous_neighbours_are_both_kept():
    places = [place("a", 0.8), place("b", 0.8)]
    assert sorted(must_sees(places, {"a", "b"}, pop(places), 3)) == ["a", "b"]


def test_a_weak_interest_is_not_enough():
    weights = {"food": 1.0, "history": 0.4, "architecture": 0.4}
    assert not must_see_eligible(place("palace", 0.9), weights, CATEGORIES)
    assert must_see_eligible(place("palace", 0.9), {**weights, "history": 0.5}, CATEGORIES)


def _flat_scorer(place, profile, context=None):
    """What the trained ranker does with well-known sights: nearly the same score for all."""
    return 1.0


def _plan_with_flat_ranker():
    # The famous sight takes two hours; six minor ones take 20 minutes each and fill a day.
    spots = far_apart(7)
    famous = place("colosseum", 0.97, duration=120, lat=spots[0][0], lon=spots[0][1])
    minor = [
        place(f"fountain-{i}", 0.3, duration=20, lat=lat, lon=lon)
        for i, (lat, lon) in enumerate(spots[1:])
    ]
    profile = deepcopy(PROFILE)
    profile["interests"] = {"history": 1.0}
    profile["daily_active_hours"] = 3  # room for the famous sight or the minor ones, not all
    result = schedule(
        places=[famous, *minor],
        profile=profile,
        dates=["2026-10-19"],
        category_map=CATEGORIES,
        destination=DESTINATION,
        scorer=_flat_scorer,
        # Walking between any two spots takes 10 minutes.
        travel_matrix=lambda chosen: {
            "ids": [p["id"] for p in chosen],
            "minutes": [[0 if a is b else 10 for b in chosen] for a in chosen],
        },
    )
    return [item["place_id"] for day in result["days"] for item in day["items"]]


def test_a_famous_sight_beats_minor_ones_under_a_flat_ranker():
    assert "colosseum" in _plan_with_flat_ranker()


def test_without_the_guarantee_the_famous_sight_was_lost(monkeypatch):
    """The bug this fixes: Rome trips on the live site had no Colosseum."""
    monkeypatch.setattr(scheduler, "must_sees", lambda *args, **kwargs: [])
    assert "colosseum" not in _plan_with_flat_ranker()


def test_the_priority_ladder_holds_whatever_the_qualities():
    """picked > kept > must-see > any other place, with qualities anywhere in 0-1."""
    lowest_must_see = scheduler.MUST_SEE_BASE
    highest_must_see = scheduler.MUST_SEE_BASE + scheduler.MUST_SEE_QUALITY_SHARE * 1.0
    lowest_kept = 0.0 + scheduler.STAY_BONUS
    highest_kept = 1.0 + scheduler.STAY_BONUS
    lowest_picked = 0.0 + scheduler.MUST_VISIT_BONUS
    best_other = 1.0
    assert best_other < lowest_must_see
    assert highest_must_see < lowest_kept
    assert highest_kept <= lowest_picked


# --- rain ------------------------------------------------------------------------------

RAIN = {"summary": "Rain likely", "rainy": True, "rain_probability": 85}
DRY = {"summary": "Sunny", "rainy": False, "rain_probability": 5}


def _rainy_trip(weather):
    """A famous outdoor ruin, ranked last by a flat ranker, among minor indoor museums."""
    spots = far_apart(9)
    ruins = place("forum", 0.95, category="landmark", duration=90, lat=spots[0][0], lon=spots[0][1])
    museums = [
        place(f"museum-{i}", 0.3, category="museum", duration=30, lat=lat, lon=lon)
        for i, (lat, lon) in enumerate(spots[1:])
    ]
    profile = deepcopy(PROFILE)
    profile["interests"] = {"history": 1.0}
    profile["daily_active_hours"] = 3
    dates = sorted(weather)
    result = schedule(
        places=[ruins, *museums],
        profile=profile,
        dates=dates,
        category_map=CATEGORIES,
        destination=DESTINATION,
        scorer=_flat_scorer,
        weather=weather,
        travel_matrix=lambda chosen: {
            "ids": [p["id"] for p in chosen],
            "minutes": [[0 if a is b else 10 for b in chosen] for a in chosen],
        },
    )
    return {day["date"]: [item["place_id"] for item in day["items"]] for day in result["days"]}


def test_an_outdoor_must_see_waits_for_the_dry_day():
    plan = _rainy_trip({"2026-10-19": RAIN, "2026-10-20": DRY})
    assert "forum" not in plan["2026-10-19"]
    assert "forum" in plan["2026-10-20"]


def test_an_outdoor_must_see_is_not_lost_when_no_dry_day_is_left():
    """Rome in December: rain on the remaining days used to drop the Colosseum and Forum."""
    plan = _rainy_trip({"2026-10-19": RAIN, "2026-10-20": RAIN})
    assert any("forum" in stops for stops in plan.values())
