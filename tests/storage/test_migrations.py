"""Migrations: ordering, idempotence, mode separation and the stand-in guard."""

import psycopg
import pytest

from wardrobe_intel.storage import STAND_IN_MARKER, LocalItems, Migrator, load_migrations

pytestmark = pytest.mark.pglite


def create_unmarked_native_tables(db) -> None:
    """What a real Wardrowbe database looks like to this project: core tables, no marker."""
    db.execute("CREATE TABLE public.users (id uuid PRIMARY KEY)")
    db.execute(
        """CREATE TABLE public.clothing_items (
             id uuid PRIMARY KEY, user_id uuid NOT NULL, name text NOT NULL DEFAULT '',
             type text NOT NULL DEFAULT '', is_archived boolean NOT NULL DEFAULT false,
             needs_wash boolean NOT NULL DEFAULT false)"""
    )


def test_bundled_migrations_are_consistent():
    migrations = load_migrations()
    assert [migration.label for migration in migrations] == [
        "0001_standalone_core",
        "0002_wardrobe_intel",
    ]
    assert [migration.standalone_only for migration in migrations] == [True, False]


def test_fresh_database_is_migrated_in_order(db):
    migrator = Migrator(db)
    assert migrator.applied() == {}
    ran = migrator.apply(standalone=True)
    assert [migration.version for migration in ran] == [1, 2]
    assert migrator.applied() == {1: "standalone_core", 2: "wardrobe_intel"}
    assert migrator.apply(standalone=True) == []  # idempotent
    tables = {
        row[0]
        for row in db.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema IN ('public', 'wardrobe_intel')"
        )
    }
    assert {
        "users",
        "clothing_items",
        "profiles",
        "profile_revisions",
        "schema_migrations",
    } <= tables
    columns = [
        row[0]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'wardrobe_intel' AND table_name = 'catalog'"
        )
    ]
    assert {
        "item_id",
        "owner_id",
        "maturity",
        "visual_hardness",
        "premium_look",
        "temp_min_c",
    } <= set(columns)


def test_marker_matches_the_python_constant(db):
    Migrator(db).apply(standalone=True)
    comment = db.execute(
        "SELECT obj_description(to_regclass('public.clothing_items'), 'pg_class')"
    ).fetchone()[0]
    assert comment == STAND_IN_MARKER
    assert LocalItems.connect(db).owner  # the registry accepts the stand-in


def test_partly_applied_history_runs_only_the_rest(db):
    migrator = Migrator(db)
    migrator.apply(standalone=True)
    db.execute(
        "DROP VIEW wardrobe_intel.catalog;"
        "DROP TABLE wardrobe_intel.profile_revisions, wardrobe_intel.profiles;"
        "DELETE FROM wardrobe_intel.schema_migrations WHERE version = 2"
    )
    assert [migration.version for migration in migrator.pending(standalone=True)] == [2]
    assert [migration.version for migration in migrator.apply(standalone=True)] == [2]
    assert set(migrator.applied()) == {1, 2}


def test_failed_migration_leaves_no_trace(db):
    migrator = Migrator(db)
    migrator.apply(standalone=True)
    db.execute("DELETE FROM wardrobe_intel.schema_migrations WHERE version = 2")
    # Make 0002 fail half way through: its final statement can no longer create the view.
    db.execute("DROP VIEW wardrobe_intel.catalog; CREATE TABLE wardrobe_intel.catalog (x int)")
    with pytest.raises(psycopg.Error):
        migrator.apply(standalone=True)
    assert migrator.applied() == {1: "standalone_core"}  # the recording is rolled back too
    db.execute("DROP TABLE wardrobe_intel.catalog")
    assert [migration.version for migration in migrator.apply(standalone=True)] == [2]
    assert db.execute("SELECT count(*) FROM wardrobe_intel.catalog").fetchone() == (0,)


def test_attached_mode_needs_the_native_tables(db):
    migrator = Migrator(db)
    assert [migration.version for migration in migrator.pending(standalone=False)] == [2]
    with pytest.raises(RuntimeError, match="not a Wardrowbe database"):
        Migrator.require_native_tables(db)
    with pytest.raises(psycopg.errors.UndefinedTable):
        migrator.apply(standalone=False)  # 0002 references public.clothing_items
    assert migrator.applied() == {} and db.execute(
        "SELECT to_regclass('wardrobe_intel.schema_migrations')"
    ).fetchone() == (None,)


def test_attached_mode_adds_only_the_extension(db):
    create_unmarked_native_tables(db)
    ran = Migrator(db).apply(standalone=False)
    assert [migration.version for migration in ran] == [2]
    columns = [
        row[0]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'clothing_items'"
        )
    ]
    assert columns == ["id", "user_id", "name", "type", "is_archived", "needs_wash"]  # untouched


def test_standalone_guard_refuses_a_foreign_items_table(db):
    create_unmarked_native_tables(db)
    with pytest.raises(psycopg.errors.RaiseException, match="not created by wardrobe-intelligence"):
        Migrator(db).apply(standalone=True)
    # The refused migration is rolled back as a whole: nothing was created or altered.
    marker = db.execute(
        "SELECT obj_description(to_regclass('public.clothing_items'), 'pg_class')"
    ).fetchone()[0]
    assert marker is None
    user_columns = [
        row[0]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'"
        )
    ]
    assert user_columns == ["id"]
    assert (
        db.execute("SELECT to_regclass('wardrobe_intel.schema_migrations')").fetchone()[0] is None
    )
