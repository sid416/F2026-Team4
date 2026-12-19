"""Trip state: every planned trip is saved so it can be fetched and re-planned later.

One row per trip. The original request is stored next to the itinerary because
re-planning needs the profile, destination and dates the trip was built from.

Two interchangeable stores with the same save/get interface, chosen by open_store():
- Postgres when DATABASE_URL is set (postgres://...). Trips and share links then survive
  restarts and redeploys, which matters on hosts whose disk is wiped (Render's free plan).
- SQLite from the standard library otherwise: no setup, fine for local development.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
    trip_id    TEXT PRIMARY KEY,
    request    TEXT NOT NULL,
    itinerary  TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# The version before the last chat change, for Undo. One per trip, with the id of the change
# it undoes. Any other save removes it, so Undo never throws away a newer change.
_UNDO_SCHEMA = """
CREATE TABLE IF NOT EXISTS trip_undo (
    trip_id    TEXT PRIMARY KEY,
    change_id  TEXT NOT NULL,
    request    TEXT NOT NULL,
    itinerary  TEXT NOT NULL
)
"""

_PG_UNDO_SCHEMA = """
CREATE TABLE IF NOT EXISTS trip_undo (
    trip_id    TEXT PRIMARY KEY,
    change_id  TEXT NOT NULL,
    request    JSONB NOT NULL,
    itinerary  JSONB NOT NULL
)
"""

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
    trip_id    TEXT PRIMARY KEY,
    request    JSONB NOT NULL,
    itinerary  JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class TripStore:
    """SQLite, one file on disk."""

    def __init__(self, path: Path | str):
        self.path = Path(path)

    def __repr__(self) -> str:
        return f"TripStore(sqlite:{self.path})"

    def _connect(self) -> sqlite3.Connection:
        # A fresh connection per call: FastAPI runs sync endpoints on a thread pool, and a
        # sqlite3 connection can't be shared across threads.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute(_SCHEMA)
        conn.execute(_UNDO_SCHEMA)
        return conn

    def save(
        self,
        trip_id: str,
        request: dict[str, Any],
        itinerary: dict[str, Any],
        undo: dict[str, Any] | None = None,
    ) -> None:
        """Insert the trip, or overwrite it if it already exists (re-planning).

        `undo` = {"change_id", "request", "itinerary"} keeps the version this one replaces;
        without it, an older one is removed.
        """
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO trips (trip_id, request, itinerary, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        trip_id,
                        json.dumps(request),
                        json.dumps(itinerary),
                        datetime.now(UTC).isoformat(timespec="seconds"),
                    ),
                )
                conn.execute("DELETE FROM trip_undo WHERE trip_id = ?", (trip_id,))
                if undo:
                    conn.execute(
                        "INSERT INTO trip_undo (trip_id, change_id, request, itinerary) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            trip_id,
                            undo["change_id"],
                            json.dumps(undo["request"]),
                            json.dumps(undo["itinerary"]),
                        ),
                    )

    def get_undo(self, trip_id: str) -> dict[str, Any] | None:
        """The version before the last chat change, or None when there is nothing to undo."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT change_id, request, itinerary FROM trip_undo WHERE trip_id = ?",
                (trip_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "change_id": row[0],
            "request": json.loads(row[1]),
            "itinerary": json.loads(row[2]),
        }

    def get(self, trip_id: str) -> dict[str, Any] | None:
        """Return {"request": ..., "itinerary": ...}, or None if there is no such trip."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT request, itinerary FROM trips WHERE trip_id = ?", (trip_id,)
            ).fetchone()
        if row is None:
            return None
        return {"request": json.loads(row[0]), "itinerary": json.loads(row[1])}


class PostgresTripStore:
    """Postgres (Neon, Supabase, Render Postgres...). Same interface as TripStore.

    Nothing connects until the first save or get, so the API starts even while the database
    is waking up (Neon's free plan pauses an idle database and resumes it on the next
    connection). One short connection per call, like the SQLite store: simple, and enough
    for this traffic.
    """

    def __init__(self, url: str, *, connect_timeout: int = 10):
        self.url = url
        self.connect_timeout = connect_timeout
        self._schema_ready = False
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        # Never print the password: host and database only.
        parts = urlsplit(self.url)
        return f"PostgresTripStore(postgres://{parts.hostname}{parts.path})"

    def _connect(self):
        import psycopg  # imported here so SQLite-only setups never need the driver

        conn = psycopg.connect(self.url, autocommit=True, connect_timeout=self.connect_timeout)
        if not self._schema_ready:
            with self._lock:
                if not self._schema_ready:
                    conn.execute(_PG_SCHEMA)
                    conn.execute(_PG_UNDO_SCHEMA)
                    self._schema_ready = True
        return conn

    def save(
        self,
        trip_id: str,
        request: dict[str, Any],
        itinerary: dict[str, Any],
        undo: dict[str, Any] | None = None,
    ) -> None:
        """Insert the trip, or overwrite it if it already exists. `undo` as in TripStore."""
        from psycopg.types.json import Jsonb

        with self._connect() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO trips (trip_id, request, itinerary, updated_at) "
                "VALUES (%s, %s, %s, now()) "
                "ON CONFLICT (trip_id) DO UPDATE SET "
                "request = EXCLUDED.request, itinerary = EXCLUDED.itinerary, updated_at = now()",
                (trip_id, Jsonb(request), Jsonb(itinerary)),
            )
            conn.execute("DELETE FROM trip_undo WHERE trip_id = %s", (trip_id,))
            if undo:
                conn.execute(
                    "INSERT INTO trip_undo (trip_id, change_id, request, itinerary) "
                    "VALUES (%s, %s, %s, %s)",
                    (
                        trip_id,
                        undo["change_id"],
                        Jsonb(undo["request"]),
                        Jsonb(undo["itinerary"]),
                    ),
                )

    def get_undo(self, trip_id: str) -> dict[str, Any] | None:
        """The version before the last chat change, or None when there is nothing to undo."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT change_id, request, itinerary FROM trip_undo WHERE trip_id = %s",
                (trip_id,),
            ).fetchone()
        if row is None:
            return None
        return {"change_id": row[0], "request": row[1], "itinerary": row[2]}

    def get(self, trip_id: str) -> dict[str, Any] | None:
        """Return {"request": ..., "itinerary": ...}, or None if there is no such trip."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT request, itinerary FROM trips WHERE trip_id = %s", (trip_id,)
            ).fetchone()
        if row is None:
            return None
        # JSONB comes back as Python dicts and lists.
        return {"request": row[0], "itinerary": row[1]}


def open_store(
    default_sqlite: Path | str, env: dict[str, str] | None = None
) -> TripStore | PostgresTripStore:
    """The store the API should use: Postgres when DATABASE_URL is set, else SQLite at
    WANDERWISE_DB (or default_sqlite)."""
    env = os.environ if env is None else env
    url = (env.get("DATABASE_URL") or "").strip()
    if url:
        if not url.startswith(("postgres://", "postgresql://")):
            raise ValueError("DATABASE_URL must start with postgres:// or postgresql://")
        return PostgresTripStore(url)
    return TripStore(env.get("WANDERWISE_DB") or default_sqlite)
