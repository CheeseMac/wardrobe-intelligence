"""The checked-in JSON Schemas must stay identical to what the Pydantic models generate."""

import json
from pathlib import Path

import pytest

from wardrobe_intel.models import Analysis, Profile

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"


@pytest.mark.parametrize(
    ("file_name", "model"),
    [("analysis.schema.json", Analysis), ("profile.schema.json", Profile)],
)
def test_schema_file_matches_model(file_name, model):
    on_disk = json.loads((SCHEMAS / file_name).read_text(encoding="utf-8"))
    assert on_disk == model.model_json_schema()


def test_schema_is_strict_everywhere():
    """Every object in the contract forbids unknown keys: the model cannot smuggle fields."""
    schema = Profile.model_json_schema()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
