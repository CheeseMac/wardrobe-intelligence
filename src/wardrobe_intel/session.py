"""Composition root: everything a write workflow needs, opened for one backend.

A :class:`WardrobeSession` bundles the database connection with the two
collaborators the workflows talk to:

``items``
    The item registry -- Wardrowbe's REST API in attached mode, or the local
    stand-in (:class:`~wardrobe_intel.storage.LocalItems`) in standalone mode.
    Both expose ``owner``, ``verify_owner``, ``preflight``, ``get``, ``create``
    and ``patch``.
``store``
    The :class:`~wardrobe_intel.storage.ProfileStore` for the same owner.

Opening a session fails closed: in standalone mode the stand-in tables are
verified and migrated; in attached mode pending migrations are reported
instead of applied (that needs an administrator DSN) and the Wardrowbe API
contract is preflighted unless the caller explicitly trusts it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from psycopg import Connection

from wardrobe_intel.storage import (
    STANDALONE,
    DatabaseConfig,
    LocalItems,
    Migrator,
    ProfileStore,
    connect,
)
from wardrobe_intel.wardrowbe import WardrowbeClient


@dataclass
class WardrobeSession:
    """One owner's open wardrobe: connection, item registry and profile store."""

    config: DatabaseConfig
    db: Connection
    items: LocalItems | WardrowbeClient
    store: ProfileStore

    @property
    def owner(self) -> str:
        return self.store.owner


@contextmanager
def open_session(config: DatabaseConfig, *, trust_api: bool = False) -> Iterator[WardrobeSession]:
    """Open a read/write session for the configured backend."""
    if config.backend == STANDALONE:
        with connect(config) as db:
            items = LocalItems.connect(db)
            items.preflight(trust_api)
            store = ProfileStore(db, items.owner)
            store.check()
            yield WardrobeSession(config, db, items, store)
        return
    with connect(config, migrate=False) as db:
        Migrator.require_native_tables(db)
        pending = Migrator(db).pending(standalone=False)
        if pending:
            raise RuntimeError(
                f"{len(pending)} extension migration(s) pending ({Migrator.labels(pending)}); "
                "apply them with an administrator DSN: `wardrobe-intel db migrate`"
            )
        api = WardrowbeClient.from_env()
        try:
            api.preflight(trust_api)
            store = ProfileStore(db, api.owner)
            store.check()
            yield WardrobeSession(config, db, api, store)
        finally:
            api.close()
