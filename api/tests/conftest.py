from __future__ import annotations

import os

import pytest

from api import main
from api.trip_chat import RateLimit
from api.trips import PostgresTripStore, TripStore

# Set TEST_DATABASE_URL (CI does) to run every API test against a real Postgres instead of
# a throwaway SQLite file. The trips table is emptied before each test.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


def empty_postgres_store() -> PostgresTripStore:

    store = PostgresTripStore(TEST_DATABASE_URL)
    with store._connect() as conn:  # creates the table on first use
        conn.execute("TRUNCATE trips, trip_undo")
    return store


@pytest.fixture(autouse=True)
def temp_trip_store(tmp_path, monkeypatch):
    """Give every test its own empty trip store instead of data/wanderwise.db."""
    store = empty_postgres_store() if TEST_DATABASE_URL else TripStore(tmp_path / "trips.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "chat_limit", RateLimit())
