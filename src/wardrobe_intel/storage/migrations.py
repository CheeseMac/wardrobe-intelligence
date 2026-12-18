"""Versioned SQL migrations for the ``wardrobe_intel`` schema.

Migrations are plain ``.sql`` files in ``storage/sql`` named
``<version>_<name>.sql`` and are applied in version order, each pending set in
a single transaction, and recorded in ``wardrobe_intel.schema_migrations``.

Files with ``standalone`` in their name create the local stand-ins for the
Wardrowbe core tables and are only applied when the database is a standalone
one (the PGlite development database). On a real Wardrowbe database those
tables already exist and must never be touched.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from importlib import resources

from psycopg import Connection

SCHEMA = "wardrobe_intel"
MIGRATIONS_TABLE = f"{SCHEMA}.schema_migrations"


@dataclass(frozen=True)
class Migration:
    """One pending or applied schema change."""

    version: int
    name: str
    sql: str
    standalone_only: bool

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


def load_migrations() -> list[Migration]:
    """All bundled migrations, sorted by version. Fails loudly on duplicate or odd numbering."""
    folder = resources.files("wardrobe_intel.storage").joinpath("sql")
    found: list[Migration] = []
    for entry in folder.iterdir():
        if not entry.name.endswith(".sql"):
            continue
        stem = entry.name[: -len(".sql")]
        version_text, _, name = stem.partition("_")
        found.append(
            Migration(
                version=int(version_text),
                name=name,
                sql=entry.read_text(encoding="utf-8"),
                standalone_only="standalone" in name,
            )
        )
    found.sort(key=lambda migration: migration.version)
    if len({migration.version for migration in found}) != len(found):
        raise RuntimeError("duplicate migration versions in storage/sql")
    return found


class Migrator:
    """Applies pending migrations over one psycopg connection (autocommit recommended)."""

    def __init__(self, db: Connection) -> None:
        self.db = db

    def applied(self) -> dict[int, str]:
        """Mapping of applied version -> name; empty on a fresh database."""
        if self.db.execute("SELECT to_regclass(%s)", (MIGRATIONS_TABLE,)).fetchone()[0] is None:
            return {}
        rows = self.db.execute(
            f"SELECT version, name FROM {MIGRATIONS_TABLE} ORDER BY version"
        ).fetchall()
        return {int(version): name for version, name in rows}

    def pending(self, standalone: bool) -> list[Migration]:
        """Migrations not yet applied, honouring the mode."""
        done = self.applied()
        return [
            migration
            for migration in load_migrations()
            if migration.version not in done and (standalone or not migration.standalone_only)
        ]

    def apply(self, standalone: bool) -> list[Migration]:
        """Apply everything pending for the mode; returns the migrations that ran."""
        todo = self.pending(standalone)
        if not todo:
            return []
        with self.db.transaction():
            self.db.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
            self.db.execute(
                f"CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} ("
                "version integer PRIMARY KEY,"
                "name text NOT NULL,"
                "applied_at timestamptz NOT NULL DEFAULT now())"
            )
            for migration in todo:
                self.db.execute(migration.sql)
                self.db.execute(
                    f"INSERT INTO {MIGRATIONS_TABLE} (version, name) VALUES (%s, %s)",
                    (migration.version, migration.name),
                )
        return todo

    @staticmethod
    def require_native_tables(db: Connection) -> None:
        """Attached mode only: refuse to proceed without the Wardrowbe core tables."""
        present = db.execute(
            "SELECT to_regclass('public.clothing_items'), to_regclass('public.users')"
        ).fetchone()
        missing = [
            name
            for name, found in zip(("clothing_items", "users"), present, strict=True)
            if not found
        ]
        if missing:
            raise RuntimeError(
                "this database is not a Wardrowbe database: missing "
                + ", ".join(f"public.{name}" for name in missing)
                + ". Attach to the Wardrowbe PostgreSQL instance or use DB_BACKEND=pglite."
            )

    @staticmethod
    def labels(migrations: Iterable[Migration]) -> str:
        return ", ".join(migration.label for migration in migrations) or "none"
