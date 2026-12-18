"""Workspace identity: durable owner, database binding, and the guards around both."""

import json
import uuid

import pytest

from wardrobe_intel.storage import IdentityError, WorkspaceIdentity
from wardrobe_intel.storage import identity as ids


def test_fresh_workspace_has_no_identity(tmp_path):
    assert ids.load(tmp_path) is None


def test_bind_creates_identity_and_marker(tmp_path):
    data_dir = tmp_path / "pglite-data"
    data_dir.mkdir()
    owner = str(uuid.uuid4())
    identity = ids.bind(tmp_path, data_dir, owner)
    assert identity.standalone_owner == owner
    assert ids.load(tmp_path) == identity
    marker = json.loads(ids.marker_file(data_dir).read_text(encoding="utf-8"))
    assert marker["workspace_id"] == identity.workspace_id
    assert marker["owner_id"] == owner
    assert ids.bind(tmp_path, data_dir, owner) == identity  # idempotent


def test_second_workspace_cannot_steal_a_bound_database(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    data_dir = first / "pglite-data"
    data_dir.mkdir(parents=True)
    ids.bind(first, data_dir, str(uuid.uuid4()))
    with pytest.raises(IdentityError, match="bound to another workspace"):
        ids.bind(second, data_dir, str(uuid.uuid4()))


def test_owner_drift_is_refused(tmp_path):
    data_dir = tmp_path / "pglite-data"
    data_dir.mkdir()
    ids.bind(tmp_path, data_dir, str(uuid.uuid4()))
    with pytest.raises(IdentityError, match="does not match"):
        ids.bind(tmp_path, data_dir, str(uuid.uuid4()))


def test_require_binding_explains_a_missing_identity(tmp_path):
    data_dir = tmp_path / "pglite-data"
    data_dir.mkdir()
    with pytest.raises(IdentityError, match="never initialised"):
        ids.require_binding(tmp_path, data_dir)


def test_require_binding_explains_a_missing_marker(tmp_path):
    data_dir = tmp_path / "pglite-data"
    data_dir.mkdir()
    identity = WorkspaceIdentity(workspace_id=str(uuid.uuid4()), standalone_owner=str(uuid.uuid4()))
    ids.save(tmp_path, identity)
    with pytest.raises(IdentityError, match="was not created by"):
        ids.require_binding(tmp_path, data_dir)


def test_unreadable_identity_file_is_reported(tmp_path):
    (tmp_path / "workspace.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(IdentityError, match="unreadable"):
        ids.load(tmp_path)
