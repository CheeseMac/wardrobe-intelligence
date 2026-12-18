"""Fixtures for the storage tests: a clean schema per test on the session's PGlite.

The session-wide in-memory host is the ``pglite_host`` fixture in
``tests/conftest.py``; it skips these tests when the host cannot run.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from wardrobe_intel.storage import (
    LocalItems,
    Migrator,
    ProfileStore,
    connect_pglite,
)


def wipe(db) -> None:
    """Drop everything the migrations create, leaving an empty database."""
    db.execute("DROP SCHEMA IF EXISTS wardrobe_intel CASCADE")
    db.execute("DROP TABLE IF EXISTS public.clothing_items, public.users CASCADE")


@pytest.fixture
def db(pglite_host) -> Iterator[psycopg.Connection]:
    """An autocommit connection to a database that is empty before and after the test."""
    with connect_pglite(pglite_host.dsn) as connection:
        wipe(connection)
        yield connection
        wipe(connection)


@pytest.fixture
def wardrobe(db):
    """A migrated standalone database: ``(LocalItems, ProfileStore)``."""
    Migrator(db).apply(standalone=True)
    items = LocalItems.connect(db)
    return items, ProfileStore(db, items.owner)
