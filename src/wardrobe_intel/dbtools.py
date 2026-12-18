"""Commands behind ``wardrobe-intel db``: inspect and maintain the wardrobe database.

Development and operations helpers around the storage layer. They never bypass
the schema -- reads go through the ``wardrobe_intel`` views -- and the only
destructive command (``reset``) deletes just the embedded database of one
workspace, after an explicit confirmation.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from wardrobe_intel.staging import read, records
from wardrobe_intel.storage import (
    HOST_DIR,
    DatabaseConfig,
    LocalItems,
    Migrator,
    PgliteConfig,
    PgliteHost,
    ProfileStore,
    connect,
    install,
)
from wardrobe_intel.storage import identity as workspace_identity
from wardrobe_intel.storage.identity import IdentityError

#: How often the ``serve`` loop wakes up; Ctrl+C is noticed within this interval.
SERVE_POLL_SECONDS = 0.5


def jsonable(value):
    """Convert database values to plain JSON types (for display and ``--json`` output)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, Path)):
        return value.isoformat() if isinstance(value, datetime) else str(value)
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def _text_width(text: str) -> int:
    """Display width of ``text`` (CJK characters occupy two cells)."""
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def print_table(rows: list[dict]) -> None:
    """Print ``rows`` as an aligned table, or a one-line notice when there are none."""
    if not rows:
        print("(no rows)")
        return
    cells = [
        {key: "" if value is None else str(jsonable(value)) for key, value in row.items()}
        for row in rows
    ]
    headers = list(cells[0])
    widths = {
        key: max(_text_width(key), *(_text_width(row[key]) for row in cells)) for key in headers
    }
    print("  ".join(key.ljust(widths[key]) for key in headers))
    for row in cells:
        print("  ".join(row[key].ljust(widths[key]) for key in headers))


def _temperature(row: dict) -> str:
    low, high = row["temp_min_c"], row["temp_max_c"]
    if low is None or high is None:
        return "-"
    return f"{low:g}..{high:g}"


def _styles(styles) -> str:
    tags = styles if isinstance(styles, list) else []
    return ",".join(f"{tag.get('tag')}:{tag.get('affinity')}" for tag in tags) or "-"


def _connect_ready(config: DatabaseConfig):
    """Connection with the schema in place.

    Standalone: pending migrations are applied automatically. Attached: nothing
    is ever migrated implicitly, the schema must already be there.
    """
    return connect(config, migrate=config.standalone)


def _owner(db, config: DatabaseConfig) -> str | None:
    """The owner to read as; ``None`` when the embedded database has none yet.

    Read paths never create an owner: a fresh database must be adopted by the
    workspace identity (``sync``/``db rebuild``), not by whichever read command
    happens to run first.
    """
    if config.standalone:
        return LocalItems.existing_owner(db)
    return str(UUID(os.environ["WARDROWBE_USER_ID"]))


def install_host() -> int:
    """Install the pinned Node.js dependencies of the PGlite host."""
    result = install(HOST_DIR)
    if result.returncode != 0:
        print((result.stderr or result.stdout).strip()[-2000:], file=sys.stderr)
        print("ERROR: npm failed; see the output above", file=sys.stderr)
        return 1
    print("PGlite host dependencies installed in", HOST_DIR)
    return 0


def status(workspace: Path, config: DatabaseConfig) -> int:
    """Show backend, server version, migrations, owner and row counts."""
    notes: list[str] = []
    with _connect_ready(config) as db:
        version = db.execute("SELECT version()").fetchone()[0]
        migrator = Migrator(db)
        applied = sorted(migrator.applied())
        pending = migrator.pending(standalone=config.standalone)
        owner = _owner(db, config)
        if owner is None:
            counts = {"items": 0, "profiles": 0, "revisions": 0}
            in_database: set[str] = set()
        else:
            store = ProfileStore(db, owner)
            counts = store.counts()
            in_database = store.linked_in_database()
    if config.standalone and owner is not None:
        notes += _identity_notes(workspace, config, owner)
    elif config.standalone:
        notes.append(
            "note:       the database has no owner yet; `sync --apply` or `db rebuild` "
            "adopts the workspace identity"
        )
    states = [read(folder / "state.json") for folder in records(workspace)]
    phases = Counter(state["phase"] for state in states)
    linked = {state["item_id"] for state in states if state["item_id"]}
    lines = [
        "backend:    "
        + (
            f"{config.backend} (standalone, embedded)"
            if config.standalone
            else f"{config.backend} (attached to Wardrowbe)"
        )
    ]
    if config.standalone:
        lines.append(f"data dir:   {config.pglite_data_dir}")
    lines += [
        f"server:     {version}",
        "migrations: applied "
        + (", ".join(f"{number:04d}" for number in applied) or "none")
        + "; pending "
        + Migrator.labels(pending),
        f"owner:      {owner or '(none yet)'}",
        "rows:       "
        f"items={counts['items']} profiles={counts['profiles']} "
        f"revisions={counts['revisions']}",
        "workspace:  "
        + (
            ", ".join(f"{phase}={count}" for phase, count in sorted(phases.items()))
            or "no staged items"
        ),
    ]
    missing = linked - in_database
    if missing:
        lines.append(
            f"note: {len(missing)} linked item(s) have no profile in this database; "
            "run `wardrobe-intel db rebuild`"
        )
    lines += notes
    print("\n".join(lines))
    return 0


def _identity_notes(workspace: Path, config: DatabaseConfig, owner: str) -> list[str]:
    """Bind an existing database to its workspace, or explain a mismatch."""
    try:
        identity = workspace_identity.load(workspace)
        if identity is not None and identity.standalone_owner not in (None, owner):
            return [
                "warning:  workspace owner "
                f"{identity.standalone_owner[:8]}… differs from the database owner {owner[:8]}…; "
                "run `db reset` then `db rebuild` to adopt the workspace identity"
            ]
        created = identity is None or identity.standalone_owner is None
        workspace_identity.bind(workspace, config.pglite_data_dir, owner)
    except IdentityError as error:
        return [f"warning:  {error}"]
    if created:
        return [
            f"identity:   bound this database to a new workspace id "
            f"({workspace_identity.workspace_file(workspace).name})"
        ]
    return []


def migrate(config: DatabaseConfig, url: str | None) -> int:
    """Apply pending migrations; attached mode needs an administrator DSN (``--url``)."""
    if url is not None:
        if config.standalone:
            raise ValueError("--url only applies to DB_BACKEND=postgres")
        config = replace(config, database_url=url)
    with connect(config, migrate=True) as db:
        applied = Migrator(db).applied()
    print(
        "applied:",
        ", ".join(f"{number:04d} {name}" for number, name in sorted(applied.items())) or "none",
    )
    return 0


def serve(config: DatabaseConfig) -> int:
    """Keep the embedded database running so GUI clients and other commands can attach."""
    if not config.standalone:
        raise ValueError("`db serve` only applies to the embedded database (DB_BACKEND=pglite)")
    host_config = PgliteConfig(data_dir=config.pglite_data_dir, port=config.pglite_port)
    with PgliteHost(host_config) as host:
        with psycopg.connect(host.dsn, autocommit=True) as db:
            Migrator(db).apply(standalone=True)
        print(f"{host.version}")
        print("listening (loopback only):", host.dsn)
        print("data directory:           ", config.pglite_data_dir)
        print(f"attach other commands with: PGLITE_PORT={host.port}")
        print("Press Ctrl+C to stop.")
        try:
            while True:
                time.sleep(SERVE_POLL_SECONDS)
        except KeyboardInterrupt:
            print("\nstopping...")
    return 0


def query(config: DatabaseConfig, sql: str, *, write: bool = False, as_json: bool = False) -> int:
    """Run ad-hoc SQL: read-only by default, committed only with ``write``.

    This is a local administration tool for the person who owns the database.
    It must never be exposed to untrusted users or to a web front end: SQL is
    executed as given.
    """
    with _connect_ready(config) as db:
        try:
            if write:
                with db.transaction():
                    db.execute(sql)
                print("committed")
                return 0
            rows = _read_only(db, sql)
        except psycopg.Error as error:
            # The statement is the user's own; the server's reason is the useful part.
            print("SQL error:", error.diag.message_primary or error, file=sys.stderr)
            return 1
    if as_json:
        print(json.dumps(jsonable(rows), ensure_ascii=False, indent=2))
    else:
        print_table(rows)
    return 0


def _read_only(db, sql: str) -> list[dict]:
    """Execute ``sql`` inside a read-only transaction and return the last result set."""
    db.execute("BEGIN")
    try:
        db.execute("SET TRANSACTION READ ONLY")
        with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute(sql)
            if cursor.description is None:
                return []
            return [dict(row) for row in cursor.fetchall()]
    finally:
        db.execute("ROLLBACK")


def catalog(config: DatabaseConfig, *, as_json: bool = False, **filters) -> int:
    """Search the catalog view with the same semantics as ``sql/queries.sql``."""
    with _connect_ready(config) as db:
        owner = _owner(db, config)
        rows = ProfileStore(db, owner).catalog(**filters) if owner is not None else []
    if as_json:
        print(json.dumps(jsonable(rows), ensure_ascii=False, indent=2))
        return 0
    print_table(
        [
            {
                "item_id": str(row["item_id"])[:8],
                "name": row["name"],
                "type": row["type"],
                "mat": row["maturity"],
                "hard": row["visual_hardness"],
                "prem": row["premium_look"],
                "temp_c": _temperature(row),
                "seasons": ",".join(row["seasons"] or []) or "-",
                "styles": _styles(row["styles"]),
            }
            for row in rows
        ]
    )
    return 0


def reset(config: DatabaseConfig, *, assume_yes: bool, workspace: Path) -> int:
    """Delete the embedded database of this workspace; workspace files are kept."""
    if not config.standalone:
        raise ValueError("`db reset` only applies to the embedded database (DB_BACKEND=pglite)")
    data_dir = config.pglite_data_dir
    if data_dir is None:
        print("Nothing to reset: the database is in memory.")
        return 0
    if not assume_yes:
        print(
            f"Refusing to delete {data_dir} without --yes. The approved snapshots in the "
            "workspace are kept; `wardrobe-intel db rebuild` restores the database from them."
        )
        return 1
    running = PgliteHost.find_running(data_dir)
    if running:
        raise RuntimeError(
            f"the database is in use by process {running['pid']}; stop it (`db serve`) first"
        )
    marker = workspace_identity.marker_file(data_dir)
    if not data_dir.exists():
        if marker.is_file():
            marker.unlink()
            print("Nothing to reset: the database is gone; removed its stale binding file.")
        else:
            print("Nothing to reset:", data_dir, "does not exist.")
        return 0
    # The data directory must belong to this workspace: this is the guard that
    # keeps `--yes` from deleting an unrelated PostgreSQL directory.
    workspace_identity.require_binding(workspace, data_dir)
    if not (data_dir / "PG_VERSION").is_file() or not (data_dir / "base").is_dir():
        raise RuntimeError(f"refusing to delete {data_dir}: it is not a PGlite data directory")
    shutil.rmtree(data_dir)
    marker.unlink(missing_ok=True)
    print("Deleted the embedded database at", data_dir)
    print(
        "Kept: every staged photo, draft, approved snapshot and the workspace identity "
        f"({workspace_identity.workspace_file(workspace).name}), so `db rebuild` restores the "
        "current profiles under the same owner and item ids."
    )
    print(
        "Lost with the database: revision history, native item state (archived / needs wash / "
        "favourite), and any change made through SQL or `db query --write`."
    )
    return 0
