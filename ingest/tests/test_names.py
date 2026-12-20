"""The checked lists of English and common names (data/cities/<city>/names.json)."""

from __future__ import annotations

import json

import pytest

from ingest.catalog import CITIES_DIR, load_city, other_names

FILES = sorted(CITIES_DIR.glob("*/names.json"))


def test_the_cities_with_local_names_have_a_list():
    assert {f.parent.name for f in FILES} >= {"rome", "paris", "barcelona", "berlin"}


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.parent.name)
def test_every_name_belongs_to_a_saved_place(file):
    places = json.loads((file.parent / "places.json").read_text(encoding="utf-8"))
    saved = {place["id"] for place in places}
    assert set(json.loads(file.read_text(encoding="utf-8"))) <= saved


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.parent.name)
def test_names_are_clean(file):
    for names in json.loads(file.read_text(encoding="utf-8")).values():
        assert names
        assert all(name == name.strip() and name for name in names)
        assert len({name.casefold() for name in names}) == len(names)


def test_other_names():
    load_city("Rome")
    assert other_names("osm:relation/1834818") == ["Colosseum", "Coliseum"]
    assert other_names("no-such-id") == []


def test_a_city_without_a_list_still_loads():
    assert all(other_names(place["id"]) == [] for place in load_city("Tokyo").places)
