"""Full JSON export and backup/restore of one workspace.

A bundle is a zip with everything the workspace knows:

* ``manifest.json`` -- format id, version, creation time, backend and owner;
* ``workspace.json`` -- the workspace identity (owner, workspace id);
* ``items/`` -- staged photos, drafts, approved snapshots, model output, evidence;
* ``db/`` -- the database rows: item state, profiles and **every revision**.

The embedded database is a derived index for current profiles, but revision
history only lives in the database, so it is exported explicitly and restored
row by row. Restore is supported into a new, empty directory, for standalone
(``pglite``) bundles only; an attached wardrobe is recovered by re-running
``migrate``/``sync`` against Wardrowbe.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from psycopg.rows import dict_row

from wardrobe_intel import __version__
from wardrobe_intel.storage import DatabaseConfig, Migrator, connect
from wardrobe_intel.storage import identity as workspace_identity

FORMAT = "wardrobe-intelligence-backup"
FORMAT_VERSION = 1
SKIP_DIRS = {"pglite-data", "backups", "__pycache__", ".git"}
SKIP_FILES = {"jobs.sqlite3", ".write-lock"}


def _jsonable(value):
    if isinstance(value, (datetime, UUID)):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def _rows(cursor) -> list[dict]:
    return [{key: _jsonable(value) for key, value in row.items()} for row in cursor.fetchall()]


def _lines(rows: list[dict]) -> bytes:
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    return (text + "\n").encode("utf-8")


def _json(payload) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _sqlite_snapshot(path: Path) -> bytes:
    """A consistent copy of a live SQLite database (the job queue)."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as handle:
        copy_path = Path(handle.name)
    try:
        source = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            destination = sqlite3.connect(copy_path)
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        return copy_path.read_bytes()
    finally:
        copy_path.unlink(missing_ok=True)


def export_bundle(workspace: Path, config: DatabaseConfig | None = None) -> dict:
    """Collect the bundle as ``{"manifest": ..., "files": {name: bytes}}``."""
    workspace = Path(workspace).resolve()
    config = config or DatabaseConfig.for_workspace(workspace)
    identity = workspace_identity.load(workspace)
    files: dict[str, bytes] = {}
    for path in sorted(workspace.rglob("*")):
        relative = path.relative_to(workspace)
        if not path.is_file() or relative.parts[0] in SKIP_DIRS:
            continue
        if relative.as_posix() in SKIP_FILES:
            continue
        files[relative.as_posix()] = path.read_bytes()
    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "tool_version": __version__,
        "created_at": datetime.now(UTC).isoformat(),
        "backend": config.backend,
        "owner": identity.standalone_owner if identity else None,
        "workspace_id": identity.workspace_id if identity else None,
    }
    jobs = workspace / "jobs.sqlite3"
    if jobs.is_file():
        # Pending analysis survives the trip; running jobs become pending on open.
        files["jobs.sqlite3"] = _sqlite_snapshot(jobs)
    files["manifest.json"] = _json(manifest)
    files.update(_database_export(config))
    return {"manifest": manifest, "files": files}


def _database_export(config: DatabaseConfig) -> dict[str, bytes]:
    """Dump the profile tables (and, standalone, the item rows) as JSON lines."""
    if not config.standalone:
        return {"db/migrations.json": _json({"applied": {}, "note": "attached wardrobe"})}
    with connect(config, migrate=False) as db:
        owner = _owner(db)
        if owner is None:
            return {"db/migrations.json": _json({"applied": {}})}
        return {
            "db/items.jsonl": _lines(_items(db, owner)),
            "db/profiles.jsonl": _lines(_profiles(db, owner)),
            "db/revisions.jsonl": _lines(_revisions(db, owner)),
            "db/migrations.json": _json(_migrations(db)),
        }


def _owner(db) -> str | None:
    row = db.execute("SELECT id FROM public.users ORDER BY created_at, id LIMIT 1").fetchone()
    return str(row[0]) if row else None


def _items(db, owner: str) -> list[dict]:
    columns = (
        "id, user_id, upload_key, name, type, subtype, brand, colors, primary_color, "
        "status, needs_wash, is_archived, favorite, notes, tags, created_at, updated_at"
    )
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute(f"SELECT {columns} FROM public.clothing_items WHERE user_id=%s", (owner,))
        return _rows(cursor)


def _profiles(db, owner: str) -> list[dict]:
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT item_id, owner_id, source_key, profile_hash, schema_version, document, "
            "approved_at, revision FROM wardrobe_intel.profiles WHERE owner_id=%s",
            (owner,),
        )
        return _rows(cursor)


def _revisions(db, owner: str) -> list[dict]:
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT r.item_id, r.revision, r.profile_hash, r.document, r.approved_at "
            "FROM wardrobe_intel.profile_revisions r "
            "JOIN wardrobe_intel.profiles p ON p.item_id=r.item_id "
            "WHERE p.owner_id=%s ORDER BY r.item_id, r.revision",
            (owner,),
        )
        return _rows(cursor)


def _migrations(db) -> dict:
    rows = db.execute("SELECT version, name FROM wardrobe_intel.schema_migrations ORDER BY version")
    return {"applied": {str(row[0]): row[1] for row in rows}}


def write_bundle(workspace: Path, out: Path, config: DatabaseConfig | None = None) -> Path:
    """Write the bundle to ``out`` and return the path."""
    bundle = export_bundle(workspace, config)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in bundle["files"].items():
            archive.writestr(name, data)
    return out


def _check_members(archive: zipfile.ZipFile) -> None:
    for info in archive.infolist():
        name = info.filename
        if name.startswith("/") or ".." in Path(name).parts or ":" in name.split("/")[0]:
            raise ValueError(f"unsafe path in bundle: {name}")


def restore_bundle(source: Path, target: Path, *, config: DatabaseConfig | None = None) -> dict:
    """Restore a bundle into a new directory and rebuild its database."""
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise ValueError(f"{target} is not empty; restore into a new directory")
    with zipfile.ZipFile(Path(source)) as archive:
        _check_members(archive)
        try:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        except KeyError as exc:
            raise ValueError("not a wardrobe-intelligence bundle: manifest.json missing") from exc
        if manifest.get("format") != FORMAT:
            raise ValueError("not a wardrobe-intelligence bundle")
        if int(manifest.get("format_version", 0)) != FORMAT_VERSION:
            raise ValueError("unsupported bundle version")
        if manifest.get("backend") != "pglite":
            raise ValueError(
                "this bundle was created from an attached wardrobe; re-run "
                "`migrate`/`sync` against Wardrowbe instead of restoring it locally"
            )
        target.mkdir(parents=True, exist_ok=True)
        for info in archive.infolist():
            if not info.is_dir():
                destination = target / info.filename
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(info))

    summary = _restore_database(target, manifest, config)
    summary["target"] = str(target)
    summary["files"] = sum(1 for path in target.rglob("*") if path.is_file())
    return summary


def _json_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _restore_database(target: Path, manifest: dict, config: DatabaseConfig | None) -> dict:
    # Never inherit PGLITE_DATA_DIR / PGLITE_PORT: a restore writes a fresh database
    # inside the target directory and nothing else.
    config = config or DatabaseConfig(
        backend="pglite",
        pglite_data_dir=(target / "pglite-data").resolve(),
        pglite_port=0,
    )
    if not config.standalone:
        raise ValueError("restore writes an embedded database; run with DB_BACKEND=pglite")
    items = _json_lines(target / "db" / "items.jsonl")
    profiles = _json_lines(target / "db" / "profiles.jsonl")
    revisions = _json_lines(target / "db" / "revisions.jsonl")
    with connect(config, migrate=False) as db:
        Migrator(db).apply(standalone=True)
        with db.transaction(), db.cursor() as cursor:
            owners = {row["user_id"] for row in items} | {row["owner_id"] for row in profiles}
            for index, owner_id in enumerate(sorted(owners)):
                cursor.execute(
                    "INSERT INTO public.users (id, email, display_name) VALUES (%s,%s,%s) "
                    "ON CONFLICT DO NOTHING",
                    (
                        owner_id,
                        f"restore-{index}@wardrobe-intelligence.invalid",
                        "Wardrobe owner",
                    ),
                )
            for row in items:
                cursor.execute(
                    """INSERT INTO public.clothing_items
                       (id,user_id,upload_key,name,type,subtype,brand,colors,primary_color,
                        status,needs_wash,is_archived,favorite,notes,tags,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (id) DO NOTHING""",
                    (
                        row["id"],
                        row["user_id"],
                        row["upload_key"],
                        row["name"],
                        row["type"],
                        row["subtype"],
                        row["brand"],
                        row["colors"],
                        row["primary_color"],
                        row["status"],
                        row["needs_wash"],
                        row["is_archived"],
                        row["favorite"],
                        row["notes"],
                        json.dumps(row["tags"], ensure_ascii=False),
                        row["created_at"],
                        row["updated_at"],
                    ),
                )
            for row in profiles:
                cursor.execute(
                    """INSERT INTO wardrobe_intel.profiles
                       (item_id,owner_id,source_key,profile_hash,schema_version,document,
                        approved_at,revision)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (item_id) DO NOTHING""",
                    (
                        row["item_id"],
                        row["owner_id"],
                        row["source_key"],
                        row["profile_hash"],
                        row["schema_version"],
                        json.dumps(row["document"], ensure_ascii=False),
                        row["approved_at"],
                        row["revision"],
                    ),
                )
            for row in revisions:
                cursor.execute(
                    """INSERT INTO wardrobe_intel.profile_revisions
                       (item_id,revision,profile_hash,document,approved_at)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (
                        row["item_id"],
                        row["revision"],
                        row["profile_hash"],
                        json.dumps(row["document"], ensure_ascii=False),
                        row["approved_at"],
                    ),
                )
    return {
        "items": len(items),
        "profiles": len(profiles),
        "revisions": len(revisions),
        "owner": manifest.get("owner"),
    }
