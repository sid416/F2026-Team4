"""Places found by their English and common names, in the saved Rome and Paris data."""

from __future__ import annotations

import json

import pytest

from ai.tests.fakes import call
from ai.trip_tools import trip_messages
from api.tests.test_trip_chat import DAY_2, ROOT, ids, plan, saved, say  # noqa: F401
from api.trip_chat import Question, Refused, _find
from ingest import catalog
from ingest.catalog import load_city

COLOSSEO = "osm:relation/1834818"
EMPTY = {"days": []}


@pytest.mark.parametrize(
    ("city", "said", "place"),
    [
        ("Rome", "Colosseum", "Colosseo"),
        ("Rome", "the colosseum", "Colosseo"),
        ("Rome", "Trevi Fountain", "Fontana di Trevi"),
        ("Rome", "St. Peter's Basilica", "Basilica di San Pietro"),
        ("Rome", "Vatican Museums", "Musei Vaticani"),
        ("Rome", "Roman Forum", "Forum Romanum"),
        ("Rome", "Spanish Steps", "Scalinata della Trinità dei Monti"),
        ("Rome", "Colosseo", "Colosseo"),  # local names still work
        ("Paris", "Eiffel Tower", "Tour Eiffel"),
        ("Paris", "the Louvre", "Musée du Louvre"),
        ("Paris", "Notre Dame", "Cathédrale Notre-Dame de Paris"),
        ("Paris", "Sacre Coeur", "Basilique du Sacré-Cœur"),
        ("Paris", "Luxembourg Gardens", "Jardin du Luxembourg"),
    ],
)
def test_found_by_english_name(city, said, place):
    data = load_city(city)
    found = _find(said, f"add {said} on day 1", data, EMPTY)
    assert {p["id"]: p["name"] for p in data.places}[found[0]] == place


def test_the_vatican_asks_which_one():
    with pytest.raises(Question) as asked:
        _find("the Vatican", "add the Vatican on day 2", load_city("Rome"), EMPTY)
    assert "Basilica di San Pietro" in str(asked.value)
    assert "Musei Vaticani" in str(asked.value)
    assert "Souvenir" not in str(asked.value)


def test_add_the_vatican_asks_st_peters_or_the_museums(say):  # noqa: F811
    trip = plan()
    body = say(
        trip, call("add_place", date=DAY_2, name="the Vatican"), message="add the Vatican on day 2"
    ).json()
    assert body == {
        "status": "question",
        "message": "Which one do you mean: Basilica di San Pietro (St Peter's Basilica) or "
        "Musei Vaticani (Vatican Museums)?",
    }
    assert saved(trip) == trip


def test_the_answer_to_which_one_is_understood():
    """"add the Vatican" ... "the museums": the model puts the two together."""
    found = _find(
        "Vatican Museums", "add the Vatican on day 2 the museums", load_city("Rome"), EMPTY
    )
    assert found == ["osm:way/112137587"]


def test_a_name_the_model_translated_is_accepted():
    assert _find("Colosseo", "add the Colosseum", load_city("Rome"), EMPTY) == [COLOSSEO]


def test_a_name_the_model_made_up_is_still_refused():
    with pytest.raises(Refused, match="didn't understand"):
        _find("Colosseo", "add something old", load_city("Rome"), EMPTY)


def test_a_stop_already_planned_is_found_by_its_english_name():
    planned = {"days": [{"items": [{"place_id": COLOSSEO}]}]}
    with pytest.raises(Refused, match="^Colosseo is already on Day 1.$"):
        _find("Colosseum", "add the colosseum on day 1", load_city("Rome"), planned)


def test_the_model_gets_the_other_names_of_each_stop():
    trip = plan()
    assert COLOSSEO in ids(trip, 1) + ids(trip, 2)
    profile = json.loads((ROOT / "fixtures" / "sample.profile.json").read_text())
    messages = trip_messages("x", "", {"itinerary": trip, "request": {"profile": profile}})
    sent = json.loads(messages[1]["content"])
    stops = {stop["place_id"]: stop for day in sent["days"] for stop in day["stops"]}
    assert stops[COLOSSEO]["also"] == ["Colosseum", "Coliseum"]
    assert any("also" not in stop for stop in stops.values())


@pytest.mark.parametrize("guess", ["Vatican Museums", "Musei Vaticani", "St Peter's Basilica"])
def test_the_model_does_not_choose_which_vatican(guess):
    with pytest.raises(Question) as asked:
        _find(guess, "add the Vatican on day 2", load_city("Rome"), EMPTY)
    assert "St Peter's Basilica" in str(asked.value)
    assert "Vatican Museums" in str(asked.value)


@pytest.mark.parametrize(
    ("model_says", "answer", "place"),
    [
        ("the Vatican", "the museums", "osm:way/112137587"),
        ("Musei Vaticani", "the museums", "osm:way/112137587"),
        ("St Peter's Basilica", "the basilica", "osm:way/244159210"),
        ("the Vatican", "St Peter's", "osm:way/244159210"),
    ],
)
def test_the_answer_settles_which_vatican(model_says, answer, place):
    said = f"add the Vatican on day 2 {answer}"
    assert _find(model_says, said, load_city("Rome"), EMPTY) == [place]


@pytest.mark.parametrize(
    ("city", "said", "name"),
    [
        ("Rome", "Trevi", "Fontana di Trevi"),  # also a neighborhood
        ("Paris", "Invalides", "Hôtel des Invalides"),  # also a neighborhood
        ("Barcelona", "MACBA", "Museu d'Art Contemporani de Barcelona"),  # also a bar
    ],
)
def test_the_famous_place_is_meant_when_a_small_one_has_the_same_name(city, said, name):
    data = load_city(city)
    [found] = _find(said, f"add {said}", data, EMPTY)
    assert {p["id"]: p["name"] for p in data.places}[found] == name


def test_the_model_gets_the_names_right_after_a_server_restart(say):  # noqa: F811
    trip = plan()
    catalog._OTHER_NAMES.clear()  # a new process has loaded no city yet
    catalog._load.cache_clear()
    say(trip, call("cannot_do"), message="remove the Colosseum")
    assert "Coliseum" in say.llm.calls[0]["messages"][1]["content"]
