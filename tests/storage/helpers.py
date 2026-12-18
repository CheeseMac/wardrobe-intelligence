"""Helpers to populate a migrated standalone database with approved garments."""

from __future__ import annotations

import hashlib

from wardrobe_intel.models import Profile
from wardrobe_intel.rules import derive
from wardrobe_intel.staging import digest
from wardrobe_intel.storage import LocalItems, ProfileStore
from wardrobe_intel.wardrowbe import native_payload


def source_key(label: str) -> str:
    """A valid 64-hex source key for a label."""
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def approved_document(profile_dict: dict, key: str) -> tuple[dict, str]:
    """Build the document ``approve`` would freeze, and its digest."""
    profile = Profile.model_validate(profile_dict)
    derived = derive(profile)
    document = {
        "profile": profile.model_dump(mode="json"),
        "derived": derived,
        "photos": {
            "main": {"original_sha256": key, "jpeg_sha256": hashlib.sha256(b"jpeg").hexdigest()}
        },
        "provenance": {"model": None, "prompt_version": None, "source": "test"},
        "native_payload": native_payload(profile, derived),
    }
    return document, digest(document)


def seed(items: LocalItems, store: ProfileStore, profiles: list[dict]) -> dict[str, str]:
    """Register and save one item per profile; returns ``name -> item_id``."""
    ids = {}
    for profile_dict in profiles:
        key = source_key(profile_dict["analysis"]["name"])
        document, profile_hash = approved_document(profile_dict, key)
        item_id = items.create(None, key)
        items.patch(item_id, document["native_payload"])
        store.save(item_id, key, profile_hash, document)
        ids[profile_dict["analysis"]["name"]] = item_id
    return ids
