"""Which stops go when a day is made lighter (optimizer/lighten.py)."""

from __future__ import annotations

import pytest

from optimizer.lighten import stops_to_drop


def day(*stops):
    """(id, minutes) -> the items and places of a day; ids starting with "eat" are meals."""
    items, places, clock = [], {}, 9 * 60
    for pid, minutes in stops:
        items.append(
            {
                "place_id": pid,
                "start": f"{clock // 60:02d}:{clock % 60:02d}",
                "end": f"{(clock + minutes) // 60:02d}:{(clock + minutes) % 60:02d}",
            }
        )
        clock += minutes
        kind = "restaurant" if pid.startswith("eat") else "museum"
        places[pid] = {"id": pid, "categories": [kind], "popularity": 0.5}
    return items, places


def drop(stops, protected=(), travel=lambda a, b: 0, popularity=None):
    items, places = day(*stops)
    for pid, value in (popularity or {}).items():
        places[pid]["popularity"] = value
    return stops_to_drop(items, places, set(protected), travel)


@pytest.mark.parametrize(("stops", "dropped"), [(2, 0), (3, 1), (4, 1), (5, 2), (6, 2), (8, 3)])
def test_about_a_third_goes_and_two_always_stay(stops, dropped):
    assert len(drop([(f"s{n}", 60) for n in range(stops)])) == dropped


def test_the_stop_that_frees_the_most_time_goes_first():
    assert drop([("a", 60), ("b", 120), ("c", 30)]) == ["b"]


def test_travel_counts_as_time_freed():
    # Everything is 5 minutes apart, except c, which is 40 from both neighbours.
    far = lambda a, b: 40 if "c" in (a, b) else 5  # noqa: E731
    assert drop([("a", 60), ("b", 60), ("c", 60), ("d", 60)], travel=far) == ["c"]


def test_must_sees_and_picked_places_stay():
    stops = [("a", 60), ("b", 120), ("c", 30)]
    assert drop(stops, protected=["b"]) == ["a"]
    assert drop(stops, protected=["a", "b", "c"]) == []


def test_meals_go_last():
    assert drop([("eat1", 120), ("a", 30), ("eat2", 90)]) == ["a"]
    assert drop([("eat1", 120), ("a", 30), ("eat2", 90)], protected=["a"]) == ["eat1"]


def test_between_equals_the_less_famous_goes():
    assert drop([("a", 60), ("b", 60), ("c", 60)], popularity={"b": 0.1}) == ["b"]
