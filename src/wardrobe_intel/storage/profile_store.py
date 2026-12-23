"""Persistence of approved garment profiles in the ``wardrobe_intel`` schema.

One implementation serves both modes because both speak the PostgreSQL wire
protocol: the Wardrowbe PostgreSQL database (attached mode) and the embedded
PGlite database (standalone mode). The invariants are the ones the importer
relies on, whichever database is behind the connection:

* every write checks that the item exists and belongs to the configured owner;
* ``save`` is idempotent for an identical approved snapshot and refuses to
  overwrite a different one;
* ``revise`` is a compare-and-swap on the previous profile hash and appends
  to the revision history in the same transaction.

Connections are expected to be in autocommit mode: write paths open explicit,
short transactions, so the connection never sits in an open transaction between
calls (PGlite lets only one transaction run at a time).
"""

from __future__ import annotations

import os
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

#: Evidence confidence a style tag needs before it counts in catalog searches.
STYLE_MIN_CONFIDENCE = 0.65


class ProfileStore:
    """Approved profiles for one owner, over one psycopg connection."""

    def __init__(self, db: Connection, owner: object) -> None:
        self.db = db
        self.owner = str(UUID(str(owner)))
        self._owns_connection = False

    @classmethod
    def connect(cls, url: str, owner: object, *, connect_timeout: int = 8) -> ProfileStore:
        """Open a connection to ``url`` (a plain psycopg DSN, not a SQLAlchemy URL)."""
        db = psycopg.connect(url, connect_timeout=connect_timeout, autocommit=True)
        store = cls(db, owner)
        store._owns_connection = True
        return store

    @classmethod
    def from_env(cls) -> ProfileStore:
        return cls.connect(os.environ["DATABASE_URL"], os.environ["WARDROWBE_USER_ID"])

    def check(self) -> None:
        """Fail unless the schema is applied and the owner exists in this database."""
        with self.db.transaction():
            found = self.db.execute(
                "SELECT to_regclass('wardrobe_intel.profiles'), "
                "to_regclass('public.clothing_items')"
            ).fetchone()
            if not all(found):
                raise RuntimeError("apply the wardrobe_intel schema first (see `db migrate`)")
            if not self.db.execute(
                "SELECT id FROM public.users WHERE id=%s", (self.owner,)
            ).fetchone():
                raise RuntimeError("owner not present in target database")

    def save(self, item_id, source_key, profile_hash, document) -> None:
        """Store the first approved snapshot of an item.

        Atomic within the database; never writes core Wardrowbe rows. A replay
        of the same snapshot is a no-op, a different snapshot for the same item
        is a conflict that must be reconciled by a person.
        """
        with self.db.transaction(), self.db.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM public.clothing_items WHERE id=%s AND user_id=%s",
                (item_id, self.owner),
            )
            if not cursor.fetchone():
                raise ValueError("item not owned by configured user in this database")
            cursor.execute(
                """INSERT INTO wardrobe_intel.profiles
                         (item_id,owner_id,source_key,profile_hash,schema_version,document)
                       VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING item_id""",
                (
                    item_id,
                    self.owner,
                    source_key,
                    profile_hash,
                    document["profile"]["schema_version"],
                    Jsonb(document),
                ),
            )
            if cursor.fetchone():
                cursor.execute(
                    """INSERT INTO wardrobe_intel.profile_revisions
                             (item_id,revision,profile_hash,document) VALUES (%s,1,%s,%s)""",
                    (item_id, profile_hash, Jsonb(document)),
                )
                return
            cursor.execute(
                """SELECT owner_id,source_key,profile_hash FROM wardrobe_intel.profiles
                       WHERE item_id=%s""",
                (item_id,),
            )
            old = cursor.fetchone()
            if not old or (str(old[0]), old[1], old[2]) != (
                self.owner,
                source_key,
                profile_hash,
            ):
                raise ValueError("profile conflict: no silent overwrite; reconcile manually")

    def revise(self, item_id, source_key, expected_hash, new_hash, document) -> None:
        """Append a new revision, only if the stored profile still has ``expected_hash``."""
        with self.db.transaction(), self.db.cursor() as cursor:
            cursor.execute(
                """SELECT p.profile_hash,p.revision
                       FROM wardrobe_intel.profiles p JOIN public.clothing_items c
                         ON c.id=p.item_id AND c.user_id=p.owner_id
                       WHERE p.item_id=%s AND p.owner_id=%s AND p.source_key=%s
                       FOR UPDATE OF p""",
                (item_id, self.owner, source_key),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError("approved profile/owner not found")
            if row[0] == new_hash:
                return  # replay after successful commit
            if row[0] != expected_hash:
                raise ValueError("revision conflict: refresh and reconcile; no overwrite")
            revision = row[1] + 1
            cursor.execute(
                """UPDATE wardrobe_intel.profiles SET profile_hash=%s,document=%s,
                       schema_version=%s,revision=%s,approved_at=now()
                       WHERE item_id=%s AND owner_id=%s""",
                (
                    new_hash,
                    Jsonb(document),
                    document["profile"]["schema_version"],
                    revision,
                    item_id,
                    self.owner,
                ),
            )
            cursor.execute(
                """INSERT INTO wardrobe_intel.profile_revisions
                         (item_id,revision,profile_hash,document) VALUES (%s,%s,%s,%s)""",
                (item_id, revision, new_hash, Jsonb(document)),
            )

    # -- reads -----------------------------------------------------------------

    def get(self, item_id) -> dict | None:
        """Current approved document of one of the owner's items, or ``None``."""
        with self.db.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                "SELECT document FROM wardrobe_intel.catalog WHERE item_id=%s AND owner_id=%s",
                (item_id, self.owner),
            )
            row = cursor.fetchone()
        return row["document"] if row else None

    def catalog(
        self,
        *,
        style: str | None = None,
        style_min: int = 70,
        temp_c: float | None = None,
        maturity_min: int | None = None,
        maturity_max: int | None = None,
        hardness_max: int | None = None,
        premium_min: int | None = None,
        include_unavailable: bool = False,
        limit: int = 500,
    ) -> list[dict]:
        """Search the catalog view; every argument is a bound parameter.

        Unavailable items (archived or needing a wash) are excluded unless
        ``include_unavailable`` is set. Unknown axis values never match a bound,
        so an unassessed garment cannot be presented as a confirmed hit.
        """
        conditions = ["owner_id = %s"]
        params: list[object] = [self.owner]
        if not include_unavailable:
            conditions.append("NOT is_archived AND NOT needs_wash")
        bounds = (
            ("maturity_min", "maturity >= %s", maturity_min),
            ("maturity_max", "maturity <= %s", maturity_max),
            ("hardness_max", "visual_hardness <= %s", hardness_max),
            ("premium_min", "premium_look >= %s", premium_min),
        )
        for name, fragment, value in bounds:
            if value is not None:
                if not 0 <= value <= 100:
                    raise ValueError(f"{name} must be between 0 and 100")
                conditions.append(fragment)
                params.append(value)
        if temp_c is not None:
            conditions.append("temp_min_c <= %s AND temp_max_c >= %s")
            params += [temp_c, temp_c]
        if style:
            conditions.append(
                """EXISTS (
                     SELECT 1 FROM jsonb_array_elements(
                         document #> '{profile,analysis,styles}') AS st(value)
                     WHERE st.value->>'tag' = %s
                       AND (st.value->>'affinity')::int >= %s
                       AND (st.value #>> '{evidence,confidence}')::numeric >= %s)"""
            )
            params += [style, style_min, STYLE_MIN_CONFIDENCE]
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        params.append(limit)
        # Not an f-string: the JSON paths contain braces.
        statement = (
            "SELECT item_id, name, type, maturity, visual_hardness, premium_look, "
            "temp_min_c, temp_max_c, "
            "document #>> '{profile,analysis,category}' AS category, "
            "document #> '{profile,analysis,styles}' AS styles, "
            "document #>> '{derived,temperature,source}' AS temperature_source, "
            "document #> '{derived,seasons}' AS seasons, "
            "document #> '{derived,review_flags}' AS review_flags, "
            "is_archived, needs_wash, revision "
            "FROM wardrobe_intel.catalog WHERE "
            + " AND ".join(conditions)
            + " ORDER BY premium_look DESC NULLS LAST, item_id LIMIT %s"
        )
        with self.db.cursor(row_factory=dict_row) as cursor:
            cursor.execute(statement, params)
            return list(cursor.fetchall())

    def revisions(self, item_id) -> list[dict]:
        """Revision history of one item, oldest first."""
        with self.db.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT r.revision, r.profile_hash, r.approved_at
                     FROM wardrobe_intel.profile_revisions r
                     JOIN wardrobe_intel.catalog c ON c.item_id = r.item_id
                    WHERE r.item_id=%s AND c.owner_id=%s
                    ORDER BY r.revision""",
                (item_id, self.owner),
            )
            return list(cursor.fetchall())

    def counts(self) -> dict[str, int]:
        """Rows owned by this owner: ``items``, ``profiles`` and ``revisions``."""
        row = self.db.execute(
            """SELECT
                 (SELECT count(*) FROM public.clothing_items WHERE user_id=%s) AS items,
                 (SELECT count(*) FROM wardrobe_intel.profiles WHERE owner_id=%s) AS profiles,
                 (SELECT count(*) FROM wardrobe_intel.profile_revisions r
                    JOIN wardrobe_intel.profiles p ON p.item_id=r.item_id
                   WHERE p.owner_id=%s) AS revisions""",
            (self.owner, self.owner, self.owner),
        ).fetchone()
        return dict(zip(("items", "profiles", "revisions"), row, strict=True))

    def linked_in_database(self) -> set[str]:
        """Item ids that currently have an approved profile in this database."""
        rows = self.db.execute(
            "SELECT item_id FROM wardrobe_intel.profiles WHERE owner_id=%s", (self.owner,)
        ).fetchall()
        return {str(row[0]) for row in rows}

    def close(self) -> None:
        if self._owns_connection:
            self.db.close()
