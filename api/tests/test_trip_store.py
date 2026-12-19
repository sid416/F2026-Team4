"""Both trip stores behave the same, and open_store picks the right one.

The Postgres cases run when TEST_DATABASE_URL is set (CI starts a Postgres service for
them) and are skipped otherwise, so the suite still runs on a laptop with no database.
"""

from __future__ import annotations

import uuid

import pytest

from api.tests.conftest import TEST_DATABASE_URL, empty_postgres_store
from api.trips import PostgresTripStore, TripStore, open_store

needs_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to test against Postgres"
)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def store(request, tmp_path):
    if request.param == "sqlite":
        return TripStore(tmp_path / "trips.db")
    return empty_postgres_store()


REQUEST = {"destination": {"name": "Lisbon"}, "start_date": "2026-12-20", "end_date": "2026-12-22"}
ITINERARY = {
    "trip_id": "x",
    "destination": "Lisboa, Portugal",
    "days": [{"date": "2026-12-20", "items": [{"name": "Pastéis de Belém", "cost": 2.5}]}],
    "score": 0.7609,
    "warnings": [],
}


def test_saved_trip_comes_back_unchanged(store):
    trip_id = str(uuid.uuid4())
    store.save(trip_id, REQUEST, ITINERARY)
    assert store.get(trip_id) == {"request": REQUEST, "itinerary": ITINERARY}


def test_saving_again_replaces_the_trip(store):
    trip_id = str(uuid.uuid4())
    store.save(trip_id, REQUEST, ITINERARY)
    replanned = {**ITINERARY, "score": 0.9}
    store.save(trip_id, REQUEST, replanned)
    assert store.get(trip_id)["itinerary"]["score"] == 0.9


def test_unknown_trip_is_none(store):
    assert store.get(str(uuid.uuid4())) is None


def test_trips_are_kept_apart(store):
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    store.save(a, REQUEST, {**ITINERARY, "trip_id": a})
    store.save(b, REQUEST, {**ITINERARY, "trip_id": b})
    assert store.get(a)["itinerary"]["trip_id"] == a
    assert store.get(b)["itinerary"]["trip_id"] == b


@needs_postgres
def test_postgres_trips_survive_a_new_store_object():
    """What a restart or redeploy does: a new process, a new store, the same database."""
    trip_id = str(uuid.uuid4())
    empty_postgres_store().save(trip_id, REQUEST, ITINERARY)
    assert PostgresTripStore(TEST_DATABASE_URL).get(trip_id)["itinerary"] == ITINERARY


# --- choosing the store ---------------------------------------------------------------


def test_sqlite_when_no_database_url(tmp_path):
    store = open_store(tmp_path / "default.db", env={})
    assert isinstance(store, TripStore) and store.path == tmp_path / "default.db"


def test_wanderwise_db_overrides_the_default_path(tmp_path):
    store = open_store(tmp_path / "default.db", env={"WANDERWISE_DB": str(tmp_path / "x.db")})
    assert store.path == tmp_path / "x.db"


def test_postgres_when_database_url_is_set(tmp_path):
    url = "postgresql://user:s3cret@db.example.com:5432/wanderwise"
    store = open_store(tmp_path / "default.db", env={"DATABASE_URL": url})
    assert isinstance(store, PostgresTripStore)
    assert "s3cret" not in repr(store), "the password must never show in logs"
    assert repr(store) == "PostgresTripStore(postgres://db.example.com/wanderwise)"


def test_a_database_url_that_is_not_postgres_is_refused(tmp_path):
    with pytest.raises(ValueError):
        open_store(tmp_path / "default.db", env={"DATABASE_URL": "mysql://db/x"})


def test_creating_a_postgres_store_does_not_connect():
    """The API must start even while the database is asleep or unreachable."""
    PostgresTripStore("postgresql://nobody@127.0.0.1:1/none")  # no error: nothing connected


def test_undo_version_is_kept_until_the_next_save(store):
    trip_id = str(uuid.uuid4())
    store.save(trip_id, REQUEST, ITINERARY)
    assert store.get_undo(trip_id) is None

    before = {"change_id": "c1", "request": REQUEST, "itinerary": ITINERARY}
    store.save(trip_id, REQUEST, {**ITINERARY, "score": 0.9}, undo=before)
    assert store.get_undo(trip_id) == before

    store.save(trip_id, REQUEST, ITINERARY)
    assert store.get_undo(trip_id) is None
