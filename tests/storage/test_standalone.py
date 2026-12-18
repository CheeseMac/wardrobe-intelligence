"""Standalone item registry: deterministic ids, ownership checks, stand-in marker."""

import uuid

import psycopg
import pytest

from tests.storage.helpers import source_key
from wardrobe_intel.storage import LocalItems
from wardrobe_intel.wardrowbe import WardrowbeClient

pytestmark = pytest.mark.pglite

#: Names the sync workflow calls on whichever item registry it is given.
WORKFLOW_SURFACE = {"owner", "verify_owner", "preflight", "get", "create", "patch", "close"}


def test_connect_resolves_one_stable_owner(wardrobe, db):
    items, _ = wardrobe
    again = LocalItems.connect(db)
    assert again.owner == items.owner
    assert db.execute("SELECT count(*) FROM public.users").fetchone() == (1,)
    assert db.execute("SELECT email FROM public.users").fetchone()[0].endswith(".invalid")


def test_create_is_idempotent_and_key_checked(wardrobe):
    items, _ = wardrobe
    key = source_key("a")
    first = items.create(None, key)
    assert items.create(None, key) == first  # an interrupted sync can safely be retried
    assert first == LocalItems.item_id_for(items.owner, key)
    for bad in ("short", "z" * 64, "A" * 64):
        with pytest.raises(ValueError, match="stable upload key"):
            items.create(None, bad)
    assert items.db.execute("SELECT count(*) FROM public.clothing_items").fetchone() == (1,)
    assert items.get(first)["type"] == "unknown"  # filled in later by the reviewed projection


def test_patch_projects_reviewed_fields_and_merges_tags(wardrobe):
    items, _ = wardrobe
    item_id = items.create(None, source_key("a"))
    updated = items.patch(
        item_id,
        {
            "name": "米白针织衫",
            "type": "sweater",
            "colors": ["beige"],
            "primary_color": "beige",
            "brand": "Example",
            "tags": {"style": ["old money"], "season": ["spring", "autumn"]},
        },
    )
    assert updated["name"] == "米白针织衫"
    assert updated["colors"] == ["beige"] and updated["type"] == "sweater"
    assert updated["tags"] == {"style": ["old money"], "season": ["spring", "autumn"]}
    merged = items.patch(item_id, {"tags": {"formality": ["smart casual"]}})
    assert merged["tags"]["style"] == ["old money"]  # a later patch never drops earlier tags
    assert items.patch(item_id, {}) == merged
    stored = items.get(item_id)
    assert (stored["id"], stored["user_id"]) == (item_id, items.owner)
    assert stored["status"] == "ready" and stored["is_archived"] is False
    assert items.db.execute(
        "SELECT name FROM public.clothing_items WHERE id=%s", (item_id,)
    ).fetchone() == ("米白针织衫",)


def test_other_owners_items_are_untouchable(wardrobe):
    items, _ = wardrobe
    other_user, other_item = uuid.uuid4(), uuid.uuid4()
    with items.db.transaction():
        items.db.execute(
            "INSERT INTO public.users (id, email, display_name) "
            "VALUES (%s, 'other@x.invalid', 'Other')",
            (other_user,),
        )
        items.db.execute(
            "INSERT INTO public.clothing_items (id, user_id) VALUES (%s, %s)",
            (other_item, other_user),
        )
    for attempt in (
        lambda: items.get(other_item),
        lambda: items.patch(other_item, {"name": "x"}),
        lambda: items.register(other_item, source_key("x")),
        lambda: items.get(uuid.uuid4()),
    ):
        with pytest.raises(ValueError, match="owner/id mismatch"):
            attempt()


def test_register_recreates_a_linked_item(wardrobe):
    items, _ = wardrobe
    item_id, key = str(uuid.uuid4()), source_key("rebuild")
    items.register(item_id, key)
    items.register(item_id, key)  # second call is a no-op
    assert items.get(item_id)["id"] == item_id
    assert items.db.execute(
        "SELECT upload_key FROM public.clothing_items WHERE id=%s", (item_id,)
    ).fetchone() == (key,)


def test_upload_key_is_unique_per_owner(wardrobe):
    items, _ = wardrobe
    key = source_key("a")
    items.create(None, key)
    with pytest.raises(psycopg.errors.UniqueViolation), items.db.transaction():
        items.db.execute(
            "INSERT INTO public.clothing_items (id, user_id, upload_key) VALUES (%s, %s, %s)",
            (uuid.uuid4(), items.owner, key),
        )


def test_refuses_an_unmarked_items_table(db):
    db.execute("CREATE TABLE public.clothing_items (id uuid PRIMARY KEY)")
    with pytest.raises(RuntimeError, match="refusing"):
        LocalItems.connect(db)


def test_same_surface_as_the_wardrowbe_client(wardrobe):
    """The sync workflow drives both registries through these names only."""
    methods = WORKFLOW_SURFACE - {"owner"}  # owner is an instance attribute on both
    assert methods <= {name for name in dir(LocalItems) if not name.startswith("_")}
    for name in methods:
        assert callable(getattr(WardrowbeClient, name))
    assert wardrobe[0].owner


def test_json_api_is_explicitly_unavailable(wardrobe):
    items, _ = wardrobe
    with pytest.raises(RuntimeError, match="no Wardrowbe API"):
        items.json("POST", "/api/v1/items/x/images")
    items.close()  # borrowed connection: nothing is closed
    assert not items.db.closed
