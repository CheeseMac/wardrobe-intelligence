"""ProfileStore on a real PostgreSQL (PGlite): ownership, idempotence, compare-and-swap, catalog."""

from pathlib import Path
from uuid import uuid4

import pytest

from tests.storage.helpers import approved_document, seed, source_key
from wardrobe_intel.storage import ProfileStore

pytestmark = pytest.mark.pglite

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_save_and_read_round_trip(wardrobe, sample_profile):
    items, store = wardrobe
    key = source_key("sweater")
    item_id = items.create(None, key)
    document, profile_hash = approved_document(sample_profile(), key)

    assert store.get(item_id) is None
    store.save(item_id, key, profile_hash, document)
    assert store.get(item_id) == document
    assert store.counts() == {"items": 1, "profiles": 1, "revisions": 1}
    assert store.linked_in_database() == {item_id}
    assert [row["revision"] for row in store.revisions(item_id)] == [1]


def test_save_requires_an_owned_item(wardrobe, sample_profile):
    _, store = wardrobe
    document, profile_hash = approved_document(sample_profile(), source_key("x"))
    with pytest.raises(ValueError, match="not owned"):
        store.save(uuid4(), source_key("x"), profile_hash, document)
    assert store.counts()["profiles"] == 0


def test_save_is_idempotent_but_never_overwrites(wardrobe, sample_profile):
    items, store = wardrobe
    key = source_key("sweater")
    item_id = items.create(None, key)
    document, profile_hash = approved_document(sample_profile(), key)
    store.save(item_id, key, profile_hash, document)
    store.save(item_id, key, profile_hash, document)  # replay after a lost acknowledgement
    assert store.counts() == {"items": 1, "profiles": 1, "revisions": 1}

    edited = sample_profile()
    edited["analysis"]["name"] = "renamed"
    changed, changed_hash = approved_document(edited, key)
    with pytest.raises(ValueError, match="profile conflict"):
        store.save(item_id, key, changed_hash, changed)
    with pytest.raises(ValueError, match="profile conflict"):  # same item, other source key
        store.save(item_id, source_key("other"), profile_hash, document)
    assert store.get(item_id) == document


def test_revise_is_compare_and_swap(wardrobe, sample_profile):
    items, store = wardrobe
    key = source_key("sweater")
    item_id = items.create(None, key)
    first, first_hash = approved_document(sample_profile(), key)
    warmer = sample_profile()
    warmer["review"].update(temp_min_c=5, temp_max_c=15)
    second, second_hash = approved_document(warmer, key)
    store.save(item_id, key, first_hash, first)

    with pytest.raises(ValueError, match="revision conflict"):
        store.revise(item_id, key, "0" * 64, second_hash, second)  # stale expectation
    store.revise(item_id, key, first_hash, second_hash, second)
    store.revise(item_id, key, first_hash, second_hash, second)  # replay of the same commit
    with pytest.raises(ValueError, match="not found"):
        store.revise(uuid4(), key, first_hash, second_hash, second)

    assert store.get(item_id) == second
    assert [row["revision"] for row in store.revisions(item_id)] == [1, 2]
    assert store.counts()["revisions"] == 2


def test_deleting_the_item_removes_its_profiles(wardrobe, sample_profile):
    items, store = wardrobe
    key = source_key("sweater")
    item_id = items.create(None, key)
    document, profile_hash = approved_document(sample_profile(), key)
    store.save(item_id, key, profile_hash, document)
    with items.db.transaction():  # the native side owns the lifecycle, never the store
        items.db.execute("DELETE FROM public.clothing_items WHERE id=%s", (item_id,))
    assert store.get(item_id) is None
    assert store.linked_in_database() == set()
    assert items.db.execute("SELECT count(*) FROM wardrobe_intel.profile_revisions").fetchone() == (
        0,
    )


def test_catalog_filters_like_the_sql_examples(wardrobe, sample_wardrobe):
    items, store = wardrobe
    seed(items, store, sample_wardrobe)

    def names(rows):
        return sorted(row["name"] for row in rows)

    hit = store.catalog(
        style="old_money", temp_c=18, maturity_min=60, hardness_max=40, premium_min=75
    )
    assert names(hit) == ["米白针织衫"]
    assert hit[0]["temperature_source"] == "heuristic" and hit[0]["seasons"] == ["spring", "autumn"]
    assert hit[0]["category"] == "sweater"  # the model's category, not the native type
    assert names(store.catalog(temp_c=5)) == ["驼色长外套"]
    assert names(store.catalog(style="old_money", style_min=90)) == [  # sorted by code point
        "炭灰西裤",
        "米白针织衫",
        "驼色长外套",
    ]
    everything = store.catalog()
    assert len(everything) == 6
    assert [row["premium_look"] for row in everything] == [90, 84, 84, 82, 78, 50]

    jeans = next(row for row in everything if row["name"] == "深蓝直筒牛仔裤")
    with items.db.transaction():
        items.db.execute(
            "UPDATE public.clothing_items SET needs_wash = true WHERE id=%s", (jeans["item_id"],)
        )
    assert len(store.catalog()) == 5
    assert len(store.catalog(include_unavailable=True)) == 6
    flagged = [row for row in store.catalog(include_unavailable=True) if row["needs_wash"]]
    assert [row["name"] for row in flagged] == ["深蓝直筒牛仔裤"]

    with pytest.raises(ValueError, match="between 0 and 100"):
        store.catalog(maturity_min=101)
    with pytest.raises(ValueError, match="limit"):
        store.catalog(limit=0)


def test_catalog_is_scoped_to_the_owner(wardrobe, sample_wardrobe):
    items, store = wardrobe
    seed(items, store, sample_wardrobe)
    stranger = ProfileStore(items.db, uuid4())
    assert stranger.catalog() == []
    assert stranger.counts() == {"items": 0, "profiles": 0, "revisions": 0}
    assert stranger.get(next(iter(store.linked_in_database()))) is None
    assert stranger.revisions(next(iter(store.linked_in_database()))) == []


def test_sql_examples_execute(wardrobe, sample_wardrobe):
    """The reference queries shipped in sql/queries.sql run as written on this server."""
    items, store = wardrobe
    seed(items, store, sample_wardrobe)
    text = (REPO_ROOT / "sql" / "queries.sql").read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
    statements = [
        part.strip().replace(":'owner'", "%s") for part in body.split(";") if part.strip()
    ]
    assert len(statements) == 4
    with items.db.cursor() as cursor:
        rows = cursor.execute(statements[0], (items.owner,)).fetchall()
        assert [row[1] for row in rows] == ["米白针织衫"]
        for statement in statements[1:]:
            cursor.execute(statement, (items.owner,)).fetchall()
