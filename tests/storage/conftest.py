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


@pytest.fixture
def synced_workspace(tmp_path, photo, sample_profile):
    """A workspace with one approved, synced item and a real embedded database."""
    from wardrobe_intel.session import open_session
    from wardrobe_intel.staging import stage_one, write
    from wardrobe_intel.storage import DatabaseConfig
    from wardrobe_intel.workflow import approve_one, sync_one

    workspace = tmp_path / "wardrobe"
    inbox = tmp_path / "inbox" / "0001"
    inbox.mkdir(parents=True)
    photo(inbox / "main.jpg")
    key, _ = stage_one(workspace, "针织衫", {"main": inbox / "main.jpg"})
    folder = workspace / "items" / key
    write(folder / "profile.json", sample_profile())
    approve_one(folder)
    config = DatabaseConfig.for_workspace(workspace)
    with open_session(config, workspace=workspace) as session:
        sync_one(folder, session.items, session.store, True, target=config.backend)
    return workspace, folder, config
