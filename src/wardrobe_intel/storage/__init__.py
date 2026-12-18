"""Persistence layer: connections, migrations and stores for the wardrobe database.

Two modes share one schema and one psycopg code path:

* **standalone** (``DB_BACKEND=pglite``, the default): an embedded PGlite
  database lives in the workspace and is served by a bundled Node.js host.
  No Wardrowbe instance, no database service.
* **attached** (``DB_BACKEND=postgres``): the real Wardrowbe PostgreSQL
  database, reached with ``DATABASE_URL``.

Typical use::

    config = DatabaseConfig.for_workspace(workspace)
    with connect(config) as db:              # host started/stopped for you
        LocalItems.connect(db)               # standalone only
        ProfileStore(db, owner).save(...)
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import Connection

from wardrobe_intel.storage.config import (
    ATTACHED,
    BACKENDS,
    DEFAULT_SERVE_PORT,
    STANDALONE,
    DatabaseConfig,
)
from wardrobe_intel.storage.identity import IdentityError, WorkspaceIdentity
from wardrobe_intel.storage.migrations import Migration, Migrator, load_migrations
from wardrobe_intel.storage.pglite import (
    HOST_DIR,
    PgliteConfig,
    PgliteHost,
    PgliteHostError,
    check_prerequisites,
    connect_pglite,
    dsn_for,
    install,
    node_version,
)
from wardrobe_intel.storage.profile_store import ProfileStore
from wardrobe_intel.storage.standalone import STAND_IN_MARKER, LocalItems

__all__ = [
    "ATTACHED",
    "BACKENDS",
    "DEFAULT_SERVE_PORT",
    "HOST_DIR",
    "STANDALONE",
    "STAND_IN_MARKER",
    "DatabaseConfig",
    "IdentityError",
    "LocalItems",
    "Migration",
    "Migrator",
    "PgliteConfig",
    "PgliteHost",
    "PgliteHostError",
    "ProfileStore",
    "WorkspaceIdentity",
    "check_prerequisites",
    "connect",
    "connect_pglite",
    "dsn_for",
    "install",
    "load_migrations",
    "node_version",
    "served_port",
]


def served_port(config: DatabaseConfig) -> int | None:
    """Port of a live ``db serve`` hosting this data directory, when it matches the config.

    Attaching is opt-in: the caller must have set ``PGLITE_PORT`` to the port
    the running host listens on. Otherwise ``None`` is returned and a private
    host is started instead (which fails with a clear message while the data
    directory is held by another process).
    """
    data_dir = config.pglite_data_dir
    if data_dir is None:
        return None
    running = PgliteHost.find_running(data_dir)
    if running and config.pglite_port and running.get("port") == config.pglite_port:
        return int(running["port"])
    return None


@contextmanager
def connect(config: DatabaseConfig, *, migrate: bool = True) -> Iterator[Connection]:
    """Yield an autocommit psycopg connection for the configured backend.

    In standalone mode the PGlite host is started and stopped around the
    connection (or reused when ``served_port`` applies) and pending migrations
    are applied automatically. In attached mode nothing is migrated implicitly;
    pass ``migrate=True`` only from an administrator command.
    """
    if config.backend == STANDALONE:
        with _connect_standalone(config, migrate=migrate) as db:
            yield db
        return
    if not config.database_url:
        raise ValueError("DATABASE_URL is required when DB_BACKEND=postgres")
    with psycopg.connect(config.database_url, autocommit=True, connect_timeout=8) as db:
        if migrate:
            Migrator.require_native_tables(db)
            Migrator(db).apply(standalone=False)
        yield db


@contextmanager
def _connect_standalone(config: DatabaseConfig, *, migrate: bool) -> Iterator[Connection]:
    port = served_port(config)
    if port is not None:
        with connect_pglite(dsn_for(port)) as db:
            if migrate:
                Migrator(db).apply(standalone=True)
            yield db
        return
    host_config = PgliteConfig(data_dir=config.pglite_data_dir, port=config.pglite_port)
    with PgliteHost(host_config) as host, connect_pglite(host.dsn) as db:
        if migrate:
            Migrator(db).apply(standalone=True)
        yield db
