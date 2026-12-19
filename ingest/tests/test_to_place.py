"""Tests for converting OSM elements into Place records."""

from pathlib import Path

import pytest

from ingest.hours import DAYS
from ingest.to_place import build_place, make_validator, with_estimates


@pytest.fixture
def validator():
    schema_path = Path(__file__).resolve().parents[2] / "contracts" / "place.schema.json"
    return make_validator(schema_path)


def test_build_place_creates_valid_museum(validator):
    element = {
        "type": "node",
        "id": 123,
        "lat": 51.5072,
        "lon": -0.1276,
        "tags": {"name": "British Museum", "tourism": "museum"},
    }

    result = build_place(
        element,
        currency="GBP",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is not None
    assert result.drop_reason is None
    assert result.place["id"] == "osm:node/123"
    assert result.place["name"] == "British Museum"
    assert result.place["lat"] == pytest.approx(51.5072)
    assert result.place["lon"] == pytest.approx(-0.1276)
    assert result.place["categories"] == ["museum"]
    assert result.place["typical_duration_minutes"] == 90
    assert result.place["hours"]["confidence"] == "inferred"
    assert result.place["source"] == "osm"
    assert result.place["last_verified"] == "2026-10-14"


def test_build_place_rejects_missing_name(validator):
    result = build_place(
        {"type": "node", "id": 1, "lat": 1.0, "lon": 2.0, "tags": {}},
        currency="USD",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is None
    assert result.drop_reason == "no_name"


def test_build_place_rejects_missing_coordinates(validator):
    result = build_place(
        {"type": "node", "id": 2, "tags": {"name": "Museum", "tourism": "museum"}},
        currency="USD",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is None
    assert result.drop_reason == "no_coords"


def test_build_place_uses_center_for_way_coordinates(validator):
    element = {
        "type": "way",
        "id": 3,
        "center": {"lat": 40.7, "lon": -74.0},
        "tags": {"name": "City Museum", "tourism": "museum"},
    }

    result = build_place(
        element,
        currency="USD",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is not None
    assert result.place["id"] == "osm:way/3"
    assert result.place["lat"] == pytest.approx(40.7)
    assert result.place["lon"] == pytest.approx(-74.0)


def test_build_place_rejects_unmapped_category(validator):
    result = build_place(
        {
            "type": "node",
            "id": 4,
            "lat": 1.0,
            "lon": 2.0,
            "tags": {"name": "Unknown Place"},
        },
        currency="USD",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is None
    assert result.drop_reason == "unmapped_category"


def test_build_place_rejects_schema_invalid_coordinates(validator):
    result = build_place(
        {
            "type": "node",
            "id": 5,
            "lat": 100.0,
            "lon": 2.0,
            "tags": {"name": "Museum", "tourism": "museum"},
        },
        currency="USD",
        fetched_date="2026-10-14",
        validator=validator,
    )

    assert result.place is None
    assert result.drop_reason == "schema_invalid"
    assert result.error is not None


def test_restaurant_with_unreadable_hours_gets_estimated_hours(validator):
    result = build_place(
        {
            "type": "node",
            "id": 6,
            "lat": 41.89,
            "lon": 12.47,
            "tags": {"name": "Trattoria", "amenity": "restaurant", "opening_hours": "Su off"},
        },
        currency="EUR",
        fetched_date="2026-10-17",
        validator=validator,
    )

    assert result.place is not None
    assert result.place["hours"]["confidence"] == "inferred", "usual restaurant hours, estimated"
    assert result.place["hours"]["mon"] == [["12:00", "15:00"], ["19:00", "23:00"]]


def test_place_closed_every_day_is_dropped(validator):
    result = build_place(
        {
            "type": "node",
            "id": 7,
            "lat": 41.89,
            "lon": 12.47,
            "tags": {"name": "Museo Chiuso", "tourism": "museum", "opening_hours": "off"},
        },
        currency="EUR",
        fetched_date="2026-10-17",
        validator=validator,
    )

    assert result.place is None
    assert result.drop_reason == "always_closed"


@pytest.mark.parametrize(
    "el_type, tags, long_structure, rough_point",
    [
        ("way", {"historic": "citywalls", "barrier": "city_wall"}, True, False),
        ("way", {"historic": "aqueduct"}, True, False),
        ("relation", {"historic": "citywalls", "type": "building"}, True, True),
        ("relation", {"historic": "citywalls", "type": "site"}, True, True),
        ("relation", {"historic": "aqueduct", "type": "waterway"}, True, True),
        ("relation", {"historic": "citywalls", "type": "multipolygon"}, True, False),
        ("way", {"historic": "ruins", "wikidata": "Q1"}, False, False),
    ],
)
def test_signals_mark_wall_pieces_and_collection_relations(
    validator, el_type, tags, long_structure, rough_point
):
    element = {
        "type": el_type,
        "id": 8,
        "center": {"lat": 41.89, "lon": 12.49},
        "tags": {"name": "Mura Aureliane", **tags},
    }
    result = build_place(element, currency="EUR", fetched_date="2026-10-17", validator=validator)

    assert result.signals["long_structure"] is long_structure
    assert result.signals["rough_point"] is rough_point


def _build(tags, validator):
    element = {"type": "node", "id": 1, "lat": 18.43, "lon": 79.13, "tags": tags}
    return build_place(element, currency="INR", fetched_date="2026-10-24", validator=validator)


def test_a_school_tagged_as_a_sight_is_left_out(validator):
    karimnagar = {"name": "sree chaitanya clg", "tourism": "viewpoint", "college": "scce"}
    result = _build(karimnagar, validator)

    assert result.place is None
    assert result.drop_reason == "school"
    school = {"name": "A School", "tourism": "attraction", "amenity": "school"}
    assert _build(school, validator).place is None


def test_a_famous_university_stays(validator):
    coimbra = {"name": "Universidade de Coimbra", "tourism": "attraction",
               "amenity": "university", "wikidata": "Q368643"}

    assert _build(coimbra, validator).place is not None


@pytest.mark.parametrize(
    "tags",
    [
        {"name": "Sabji Market", "amenity": "marketplace"},
        {"name": "Footware market", "amenity": "marketplace"},
        {"name": "Plaque", "historic": "memorial", "tourism": "attraction"},
        {"name": "Some Hill View", "tourism": "viewpoint"},
    ],
)
def test_an_unknown_market_landmark_or_viewpoint_is_left_out(validator, tags):
    result = _build(tags, validator)

    assert result.place is None
    assert result.drop_reason == "not_famous"


@pytest.mark.parametrize(
    "tags",
    [
        {"name": "Crawford Market", "amenity": "marketplace", "wikidata": "Q3631430"},
        {"name": "Gateway of India", "tourism": "attraction", "wikidata": "Q190711"},
        {"name": "Local History Museum", "tourism": "museum"},
        {"name": "Sharma Dhaba", "amenity": "restaurant"},
        {"name": "Old City Wall", "historic": "citywalls"},
    ],
)
def test_famous_places_typed_sights_venues_and_wall_pieces_stay(validator, tags):
    assert _build(tags, validator).place is not None


@pytest.mark.parametrize(
    "tags, shown",
    [
        ({"name": "پستا ہاؤس", "name:en": "Pista House", "amenity": "restaurant"}, "Pista House"),
        ({"name": "Musée du Louvre", "tourism": "museum"}, "Musée du Louvre"),
        ({"name": "Grand Palais", "name:en": "Great Palace", "tourism": "museum"}, "Grand Palais"),
        ({"name": "सायन किल्ला", "name:en": "Sion Fort", "historic": "fort"}, "Sion Fort"),
        ({"name": "東京国立博物館", "int_name": "Tokyo National Museum", "tourism": "museum"},
         "Tokyo National Museum"),
    ],
)
def test_places_are_shown_with_an_english_or_latin_name(validator, tags, shown):
    assert _build(tags, validator).place["name"] == shown


def test_a_place_with_no_english_name_is_left_out(validator):
    result = _build({"name": "امپیریل ملٹی کزن ریسٹورنٹ", "amenity": "restaurant"}, validator)

    assert result.place is None
    assert result.drop_reason == "no_english_name"


def test_a_famous_temple_or_mosque_is_a_sight_an_unknown_shrine_is_not(validator):
    siddhivinayak = {"name": "Siddhivinayak Temple", "amenity": "place_of_worship",
                     "religion": "hindu", "wikidata": "Q3349434"}
    haji_ali = {"name": "Haji Ali Dargah", "amenity": "place_of_worship",
                "religion": "muslim", "wikidata": "Q1567553"}
    shrine = {"name": "Hanuman Mandir", "amenity": "place_of_worship", "religion": "hindu"}

    assert _build(siddhivinayak, validator).place["categories"] == ["landmark"]
    assert _build(haji_ali, validator).place is not None
    assert _build(shrine, validator).drop_reason == "not_famous"


@pytest.mark.parametrize(
    "tags",
    [
        {"name": "Domino's Pizza", "brand": "Domino's", "amenity": "restaurant"},
        {"name": "Starbucks", "amenity": "cafe"},
        {"name": "KFC Banjara Hills", "amenity": "restaurant"},
    ],
)
def test_a_global_chain_outlet_is_left_out(validator, tags):
    assert _build(tags, validator).drop_reason == "global_chain"


@pytest.mark.parametrize(
    "tags",
    [
        {"name": "Pista House", "brand": "Pista House", "amenity": "restaurant"},
        {"name": "Paradise Biryani", "brand": "Paradise", "amenity": "restaurant"},
        {"name": "Subway Inn", "brand": "Subway Inn", "amenity": "bar"},
        {"name": "Kfcafe Corner", "amenity": "cafe"},
    ],
)
def test_local_chains_and_lookalike_names_stay(validator, tags):
    assert _build(tags, validator).place is not None


def test_a_saved_place_without_hours_or_price_gets_estimates():
    """Rome's saved data predates estimates: it is filled in when loaded."""
    old = {
        "id": "osm:node/9", "name": "Trattoria", "categories": ["restaurant"],
        "hours": {**{d: None for d in DAYS}, "confidence": "unknown"},
        "cost": {"amount": 0.0, "currency": "EUR", "confidence": "unknown"},
    }
    place = with_estimates(old)

    assert place["hours"]["confidence"] == "inferred"
    assert place["cost"] == {"amount": 25.0, "currency": "EUR", "confidence": "inferred"}
    assert old["cost"]["confidence"] == "unknown", "the saved record is not changed"
    known = {**old, "hours": place["hours"], "cost": place["cost"]}
    assert with_estimates(known) is known


ALL_DAY = [["00:00", "23:59"]]
DAYTIME = [["10:00", "18:00"]]


def _saved(name, amount, cost_confidence, hours=ALL_DAY, hours_confidence="inferred"):
    return {
        "id": "osm:way/1", "name": name, "categories": ["monument", "landmark"],
        "hours": {**{d: hours for d in DAYS}, "confidence": hours_confidence},
        "cost": {"amount": amount, "currency": "EUR", "confidence": cost_confidence},
    }


def test_the_eiffel_tower_is_built_with_a_ticket_and_daytime_hours(validator):
    place = _build({"name": "Tour Eiffel", "tourism": "attraction", "historic": "monument",
                    "man_made": "tower", "wikidata": "Q243"}, validator).place

    assert place["categories"][0] == "monument"
    assert place["cost"]["amount"] > 0 and place["cost"]["confidence"] == "inferred"
    assert all(place["hours"][d] == DAYTIME for d in DAYS)
    assert place["hours"]["confidence"] == "inferred"


def test_the_saved_arc_de_triomphe_gets_daytime_hours_and_keeps_its_price():
    old = _saved("Arc de Triomphe", 12.0, "known")
    place = with_estimates(old)

    assert all(place["hours"][d] == DAYTIME for d in DAYS)
    assert place["hours"]["confidence"] == "inferred"
    assert place["cost"] == old["cost"]
    assert old["hours"]["mon"] == ALL_DAY, "the saved record is not changed"


def test_a_saved_estimated_ticket_is_not_reset_to_free():
    place = with_estimates(_saved("Tower", 24.0, "inferred"))

    assert place["cost"]["amount"] == 24.0
    assert place["hours"]["mon"] == DAYTIME


@pytest.mark.parametrize("place", [
    _saved("Free square", 0.0, "inferred"),
    _saved("Really open all day", 12.0, "known", hours_confidence="known"),
    _saved("Checked hours", 12.0, "known", hours=[["09:00", "22:00"]]),
])
def test_other_saved_hours_stay(place):
    assert with_estimates(place) is place


@pytest.mark.parametrize(("pid", "cats", "currency", "price"), [
    ("osm:way/5013364", ["monument", "landmark"], "EUR", 24.0),  # Tour Eiffel
    ("osm:node/3060887211", ["viewpoint"], "GBP", 20.0),  # View from the Shard
])
def test_a_listed_tower_saved_as_free_gets_an_estimated_ticket(pid, cats, currency, price):
    old = {**_saved("Tower", 0.0, "inferred"), "id": pid, "categories": cats}
    old["cost"]["currency"] = currency
    place = with_estimates(old)

    assert place["cost"] == {"amount": price, "currency": currency, "confidence": "inferred"}
    assert all(place["hours"][d] == DAYTIME for d in DAYS)
    assert place["hours"]["confidence"] == "inferred"


def test_a_listed_tower_keeps_a_known_price():
    old = {**_saved("Tour Eiffel", 36.0, "known"), "id": "osm:way/5013364"}

    assert with_estimates(old)["cost"] == old["cost"]


def test_a_paid_place_with_real_all_day_hours_stays_open_all_day(validator):
    built = _build({"name": "Tour Eiffel", "tourism": "attraction", "historic": "monument",
                    "man_made": "tower", "wikidata": "Q243", "opening_hours": "24/7"},
                   validator).place

    assert built["cost"]["amount"] > 0
    assert built["hours"]["confidence"] == "known"
    assert all(built["hours"][d] == ALL_DAY for d in DAYS)
    assert with_estimates(built) is built
