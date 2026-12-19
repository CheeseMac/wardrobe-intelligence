"""Backup and restore: identity, photos, current profiles and full revision history."""

import json
import zipfile

import pytest

from wardrobe_intel import backup
from wardrobe_intel.session import open_session
from wardrobe_intel.staging import digest, read, write
from wardrobe_intel.storage import DatabaseConfig

pytestmark = pytest.mark.pglite


def test_backup_restore_round_trip(synced_workspace, tmp_path):
    workspace, folder, config = synced_workspace
    state = read(folder / "state.json")
    revised = read(folder / "approved.json")
    revised["derived"]["temperature"]["min_c"] = 5
    new_hash = digest(revised)
    with open_session(config, workspace=workspace) as session:
        session.store.revise(
            state["item_id"], state["source_key"], state["approved_hash"], new_hash, revised
        )
    write(folder / "approved.json", revised)
    state["approved_hash"] = new_hash
    write(folder / "state.json", state)

    bundle = backup.write_bundle(workspace, tmp_path / "backup.zip", config)
    summary = backup.restore_bundle(bundle, tmp_path / "restored")
    assert summary["items"] == 1 and summary["profiles"] == 1 and summary["revisions"] == 2

    restored = tmp_path / "restored"
    identity_before = json.loads((workspace / "workspace.json").read_text(encoding="utf-8"))
    identity_after = json.loads((restored / "workspace.json").read_text(encoding="utf-8"))
    assert identity_after["standalone_owner"] == identity_before["standalone_owner"]
    assert (restored / "items" / folder.name / "photos" / "main.jpg").is_file()

    restored_config = DatabaseConfig.for_workspace(restored)
    with open_session(restored_config, workspace=restored) as session:
        rows = session.store.catalog()
        assert [row["name"] for row in rows] == ["米白针织衫"]
        assert len(session.store.revisions(rows[0]["item_id"])) == 2
        assert session.owner == identity_before["standalone_owner"]

    with pytest.raises(ValueError, match="not empty"):
        backup.restore_bundle(bundle, restored)


def test_restore_refuses_unsafe_paths(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"format": backup.FORMAT, "format_version": 1})
        )
        archive.writestr("../escape.txt", "x")
    with pytest.raises(ValueError, match="unsafe path"):
        backup.restore_bundle(evil, tmp_path / "target")
    assert not (tmp_path / "escape.txt").exists()


def test_restore_ignores_pglite_environment(synced_workspace, tmp_path, monkeypatch):
    workspace, _folder, config = synced_workspace
    bundle = backup.write_bundle(workspace, tmp_path / "backup.zip", config)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("PGLITE_DATA_DIR", str(elsewhere))
    monkeypatch.setenv("PGLITE_PORT", "55999")
    summary = backup.restore_bundle(bundle, tmp_path / "restored")
    assert summary["items"] == 1
    assert (tmp_path / "restored" / "pglite-data" / "PG_VERSION").is_file()
    assert list(elsewhere.iterdir()) == []  # the environment's directory was never touched


def test_backup_carries_pending_jobs(synced_workspace, tmp_path):
    from wardrobe_intel.jobs import JobQueue

    workspace, folder, config = synced_workspace
    queue = JobQueue(workspace)
    queue.enqueue("analyze", folder.name)
    queue.close()

    bundle = backup.write_bundle(workspace, tmp_path / "backup.zip", config)
    assert "jobs.sqlite3" in zipfile.ZipFile(bundle).namelist()

    backup.restore_bundle(bundle, tmp_path / "restored")
    restored = JobQueue(tmp_path / "restored")
    jobs = restored.list()
    restored.close()
    assert len(jobs) == 1 and jobs[0]["kind"] == "analyze" and jobs[0]["status"] == "pending"
