from __future__ import annotations

import os

import pytest

from api import main
from api.trip_chat import ChatLimits
from api.trips import PostgresTripStore, TripStore
from ranker import model as ranker_model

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
    monkeypatch.setattr(main, "chat_limit", ChatLimits())


@pytest.fixture(autouse=True)
def no_local_ranker(tmp_path, monkeypatch):
    """Plan without a trained ranker, as on GitHub. models/ranker.txt is not in git, so a
    computer that has one would plan other stops. The file itself is never touched."""
    monkeypatch.setattr(ranker_model, "MODEL_PATH", tmp_path / "no-ranker.txt")
