"""Standalone mode: a local stand-in for the Wardrowbe item registry.

Without a Wardrowbe instance there is no native API to create items through.
:class:`LocalItems` provides exactly the part of
:class:`~wardrobe_intel.wardrowbe.WardrowbeClient` that the sync workflow calls,
backed by the ``public.clothing_items`` / ``public.users`` stand-ins created by
migration ``0001``. The workflow's state machine and the profile store's
ownership checks therefore run unchanged.

Guarantees kept:

* item ids derive from (owner, source key), so retrying an interrupted sync
  yields the same id instead of a duplicate item;
* ownership is verified on every read and write;
* the stand-in tables are recognised by a table comment, and this class
  refuses to touch a ``public.clothing_items`` it did not create.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

#: Must equal the COMMENT set by 0001_standalone_core.sql (a test pins this).
STAND_IN_MARKER = "wardrobe-intelligence standalone stand-in; not a Wardrowbe table"
ITEM_NAMESPACE = uuid.UUID("05a0dd22-7a66-49fd-a2fc-9f057245b3bb")
OWNER_EMAIL = "owner@wardrobe-intelligence.invalid"
OWNER_NAME = "Wardrobe owner"
HEX = set("0123456789abcdef")


class LocalItems:
    """Item registry of the embedded database; one owner, no authentication."""

    def __init__(self, db: Connection) -> None:
        self.db = db
        self.owner: str | None = None

    @classmethod
    def connect(cls, db: Connection, preferred_owner: str | None = None) -> LocalItems:
        """Verify the stand-ins and resolve the single local owner.

        ``preferred_owner`` is the owner recorded by the workspace. A database
        that already holds a different owner belongs to something else and is
        refused instead of silently adopted.
        """
        items = cls(db)
        items.verify_stand_in()
        items.owner = str(items.ensure_owner(preferred_owner))
        return items

    @staticmethod
    def existing_owner(db: Connection) -> str | None:
        """The owner already present in this database, without creating one."""
        row = db.execute("SELECT id FROM public.users ORDER BY created_at, id LIMIT 1").fetchone()
        return str(row[0]) if row else None

    def verify_stand_in(self) -> None:
        # obj_description(...) is NULL when the table is missing or unmarked.
        comment = self.db.execute(
            "SELECT obj_description(to_regclass('public.clothing_items'), 'pg_class')"
        ).fetchone()[0]
        if comment != STAND_IN_MARKER:
            raise RuntimeError(
                "public.clothing_items was not created by wardrobe-intelligence standalone "
                "mode; refusing to use it as a stand-in"
            )

    def ensure_owner(self, preferred_owner: str | None = None) -> uuid.UUID:
        """The one local user: existing row, ``preferred_owner`` on an empty database, or new."""
        row = self.db.execute(
            "SELECT id FROM public.users ORDER BY created_at, id LIMIT 1"
        ).fetchone()
        if row:
            if preferred_owner is not None and str(row[0]) != str(preferred_owner):
                raise RuntimeError(
                    f"this database already belongs to owner {row[0]}, but the workspace "
                    f"expects {preferred_owner}; reset the database (`db reset`) and rebuild "
                    "from this workspace to adopt its identity"
                )
            return row[0]
        candidate = uuid.UUID(str(preferred_owner)) if preferred_owner else uuid.uuid4()
        with self.db.transaction():
            inserted = self.db.execute(
                """INSERT INTO public.users (id, email, display_name)
                   VALUES (%s, %s, %s) ON CONFLICT (email) DO NOTHING RETURNING id""",
                (candidate, OWNER_EMAIL, OWNER_NAME),
            ).fetchone()
        if inserted:
            return inserted[0]
        by_email = "SELECT id FROM public.users WHERE email=%s"
        row = self.db.execute(by_email, (OWNER_EMAIL,)).fetchone()
        if preferred_owner is not None and str(row[0]) != str(preferred_owner):
            raise RuntimeError(
                f"this database already belongs to owner {row[0]}, but the workspace "
                f"expects {preferred_owner}; reset the database (`db reset`) and rebuild "
                "from this workspace to adopt its identity"
            )
        return row[0]

    @staticmethod
    def item_id_for(owner: str, source_key: str) -> str:
        """Deterministic item id: the same staged photo for the same owner is one item."""
        return str(uuid.uuid5(ITEM_NAMESPACE, f"{owner}:{source_key}"))

    def verify_owner(self) -> None:
        if (
            self.owner is None
            or not self.db.execute(
                "SELECT 1 FROM public.users WHERE id=%s", (self.owner,)
            ).fetchone()
        ):
            raise RuntimeError("standalone owner is not set up; call LocalItems.connect()")

    def preflight(self, trust_api: bool = False) -> None:
        """No remote contract to verify in standalone mode."""
        self.verify_owner()

    def get(self, item_id) -> dict:
        row = self._fetch(item_id)
        if not row or str(row["user_id"]) != self.owner:
            raise ValueError("item owner/id mismatch")
        return {**row, "id": str(row["id"]), "user_id": str(row["user_id"])}

    def create(self, main, key: str) -> str:
        """Register the item for the staged photo ``main`` (path kept for interface parity).

        Idempotent: an upload key names exactly one item per owner
        (``UNIQUE (user_id, upload_key)``), so replaying an interrupted sync
        resolves to the item created by the first attempt. The photo itself
        stays in the private workspace; the database stores hashes and
        metadata, never image bytes.
        """
        if len(key) != 64 or not set(key) <= HEX:
            raise ValueError("invalid stable upload key")
        self.verify_owner()
        item_id = self.item_id_for(self.owner, key)
        with self.db.transaction():
            created = self.db.execute(
                """INSERT INTO public.clothing_items (id, user_id, upload_key)
                   VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
                (item_id, self.owner, key),
            ).fetchone()
        if created:
            return item_id
        existing = self.db.execute(
            "SELECT id FROM public.clothing_items WHERE user_id=%s AND upload_key=%s",
            (self.owner, key),
        ).fetchone()
        if not existing:
            # Only reachable if the derived id was taken by a row with another upload key.
            raise RuntimeError("derived item id is already in use; inspect the items table")
        return str(existing[0])

    def register(self, item_id, key: str) -> None:
        """Re-create the row of an item the workspace already links to (``db rebuild``)."""
        self.verify_owner()
        with self.db.transaction():
            self.db.execute(
                """INSERT INTO public.clothing_items (id, user_id, upload_key)
                   VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
                (str(uuid.UUID(str(item_id))), self.owner, key),
            )
        self.get(item_id)  # ownership check

    def patch(self, item_id, payload: Mapping) -> dict:
        """Apply the reviewed native projection (name, type, colours, brand, tags)."""
        current = self.get(item_id)
        columns = {
            "name": "name",
            "type": "type",
            "colors": "colors",
            "primary_color": "primary_color",
            "brand": "brand",
        }
        assignments: list[str] = []
        params: list[object] = []
        for field, column in columns.items():
            if field in payload:
                assignments.append(f"{column} = %s")
                params.append(payload[field])
        if "tags" in payload:
            assignments.append("tags = %s")
            params.append(Jsonb({**(current.get("tags") or {}), **payload["tags"]}))
        if not assignments:
            return current
        assignments.append("updated_at = now()")
        params += [item_id, self.owner]
        with self.db.transaction():
            self.db.execute(
                f"""UPDATE public.clothing_items SET {", ".join(assignments)}
                     WHERE id=%s AND user_id=%s""",
                params,
            )
        return self.get(item_id)

    def json(self, method: str, path: str, **kwargs) -> dict:
        raise RuntimeError(
            "standalone mode has no Wardrowbe API; evidence photos stay in the local workspace"
        )

    def close(self) -> None:
        """The connection is borrowed from the caller and stays open."""

    def _fetch(self, item_id) -> dict | None:
        with self.db.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id, user_id, name, type, tags, colors, primary_color, status,
                          needs_wash, is_archived
                     FROM public.clothing_items WHERE id=%s""",
                (str(uuid.UUID(str(item_id))),),
            )
            return cursor.fetchone()
