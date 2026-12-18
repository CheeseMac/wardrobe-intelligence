"""Whole standalone flow through the real CLI and an on-disk PGlite database.

stage -> approve -> sync --apply -> catalog -> reset -> rebuild, and attaching
to a running host. Every command starts (or attaches to) a host process
against the same data directory, exactly as a developer would run them.
"""

import json
from pathlib import Path

import pytest

from wardrobe_intel.cli import main
from wardrobe_intel.staging import read, write
from wardrobe_intel.storage import (
    DatabaseConfig,
    LocalItems,
    Migrator,
    PgliteConfig,
    PgliteHost,
    connect,
    connect_pglite,
    dsn_for,
)

pytestmark = pytest.mark.pglite

NAMES = ("米白针织衫", "深蓝直筒牛仔裤")


class Cli:
    """``cli(*arguments)`` runs ``wardrobe-intel --workspace <dir> ...``.

    Returns the exit code and the combined output of the call.
    """

    def __init__(self, workspace, capsys) -> None:
        self.workspace = workspace
        self._capsys = capsys

    def __call__(self, *arguments: str) -> tuple[int, str]:
        code = main(["--workspace", str(self.workspace), *arguments])
        captured = self._capsys.readouterr()
        return code, captured.out + captured.err


@pytest.fixture
def cli(tmp_path, capsys) -> Cli:
    return Cli(tmp_path / "wardrobe", capsys)


def stage_and_approve(cli: Cli, photo, sample_profile, names=NAMES) -> list:
    inbox = cli.workspace.parent / "inbox"
    for index in range(len(names)):
        photo(inbox / f"{index:04d}.png", color=("white", "navy")[index % 2])
    code, out = cli("stage", str(inbox))
    assert code == 0, out
    folders = sorted((cli.workspace / "items").iterdir())
    for folder, name in zip(folders, names, strict=True):
        document = sample_profile()
        document["analysis"]["name"] = name
        write(folder / "profile.json", document)
    code, out = cli("approve", *[folder.name for folder in folders])
    assert code == 0, out
    return folders


def test_standalone_round_trip(cli, photo, sample_profile):
    folders = stage_and_approve(cli, photo, sample_profile)

    code, out = cli("sync", "--apply")
    assert code == 0, out
    states = [read(folder / "state.json") for folder in folders]
    assert [state["phase"] for state in states] == ["synced", "synced"]
    item_ids = [state["item_id"] for state in states]
    assert len(set(item_ids)) == 2 and all(len(item_id) == 36 for item_id in item_ids)
    assert len({state["owner_id"] for state in states}) == 1

    data_dir = cli.workspace / "pglite-data"
    assert (data_dir / "PG_VERSION").is_file()
    assert not (data_dir / ".host.lock").exists()  # released when the command exits

    code, out = cli("sync", "--apply")  # replay: nothing is duplicated
    assert code == 0 and out.count("already synced") == 2, out

    code, out = cli("db", "status")
    assert code == 0 and "synced=2" in out and "items=2 profiles=2 revisions=2" in out, out
    assert "pending none" in out

    code, out = cli("db", "catalog", "--style", "old_money", "--temp", "18", "--json")
    assert code == 0, out
    rows = json.loads(out)
    # Both items carry the sample profile (only the names differ), so both match.
    assert sorted(row["name"] for row in rows) == sorted(NAMES)
    assert {row["item_id"] for row in rows} == set(item_ids)

    code, out = cli(
        "db",
        "query",
        "select name, type, tags->'season' as season from public.clothing_items order by name",
    )
    assert code == 0 and "sweater" in out and "米白针织衫" in out, out


def test_reset_and_rebuild_restore_the_database(cli, photo, sample_profile):
    folders = stage_and_approve(cli, photo, sample_profile)
    code, out = cli("sync", "--apply")
    assert code == 0, out
    before = [read(folder / "state.json")["item_id"] for folder in folders]

    code, out = cli("db", "reset", "--yes")
    assert code == 0 and not (cli.workspace / "pglite-data").exists(), out
    assert all((folder / "approved.json").exists() for folder in folders)  # workspace untouched

    code, out = cli("db", "status")
    assert code == 0 and "2 linked item(s) have no profile" in out, out

    code, out = cli("db", "rebuild")
    assert code == 0 and out.count("rebuilt") == 2, out

    code, out = cli("db", "catalog", "--json")
    assert code == 0, out
    assert sorted(row["name"] for row in json.loads(out)) == sorted(NAMES)
    code, out = cli("db", "status")
    assert "profiles=2" in out and "have no profile" not in out, out
    # The workspace keeps pointing at the item ids it was synced with.
    assert [read(folder / "state.json")["item_id"] for folder in folders] == before


def test_attach_to_a_serving_host(cli, photo, sample_profile, monkeypatch):
    """Another command joins a running host only when told its port."""
    stage_and_approve(cli, photo, sample_profile, names=NAMES[:1])
    data_dir = cli.workspace / "pglite-data"
    host = PgliteHost(PgliteConfig(data_dir=data_dir)).start()  # what ``db serve`` does
    port = host.port
    try:
        with connect_pglite(dsn_for(port)) as db:
            Migrator(db).apply(standalone=True)

        code, out = cli("sync", "--apply")
        assert code == 1 and "already in use" in out and "PGLITE_PORT" in out, out

        monkeypatch.setenv("PGLITE_PORT", str(port))
        code, out = cli("sync", "--apply")
        assert code == 0 and out.count("synced") == 1, out
        with connect_pglite(dsn_for(port)) as db:  # written through the attached session
            assert db.execute("SELECT count(*) FROM wardrobe_intel.profiles").fetchone() == (1,)
    finally:
        host.stop()
    assert not (data_dir / ".host.lock").exists()

    code, out = cli("db", "status")  # host gone: the next command starts its own again
    assert code == 0 and "profiles=1" in out, out


def test_replayed_sync_after_rebuild_is_safe(cli, photo, sample_profile):
    """After a rebuild the registry maps the same source key to the same item id."""
    folders = stage_and_approve(cli, photo, sample_profile, names=NAMES[:1])
    assert cli("sync", "--apply")[0] == 0
    assert cli("db", "reset", "--yes")[0] == 0
    assert cli("db", "rebuild")[0] == 0
    state = read(folders[0] / "state.json")
    with connect(DatabaseConfig.for_workspace(cli.workspace)) as db:
        items = LocalItems.connect(db)
        assert items.create(None, state["source_key"]) == state["item_id"]
        assert items.db.execute("SELECT count(*) FROM public.clothing_items").fetchone() == (1,)


def test_identity_survives_reset_and_rebuild(cli, photo, sample_profile):
    """The reviewer's scenario: reset, rebuild, then keep editing the same items."""
    folders = stage_and_approve(cli, photo, sample_profile, names=NAMES[:1])
    assert cli("sync", "--apply")[0] == 0
    identity = json.loads((cli.workspace / "workspace.json").read_text(encoding="utf-8"))
    marker_path = Path(str(cli.workspace / "pglite-data") + ".wardrobe-intelligence.json")
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["workspace_id"] == identity["workspace_id"]
    owner = identity["standalone_owner"]
    before = read(folders[0] / "state.json")
    assert before["owner_id"] == owner and before["target"] == "pglite"

    assert cli("db", "reset", "--yes")[0] == 0
    assert not (cli.workspace / "pglite-data").exists() and not marker_path.exists()
    assert cli("db", "rebuild")[0] == 0
    after = read(folders[0] / "state.json")
    assert after["item_id"] == before["item_id"] and after["owner_id"] == owner

    # A new item staged after the rebuild syncs under the same owner.
    inbox = cli.workspace.parent / "inbox2"
    photo(inbox / "0002.png", "navy")
    assert cli("stage", str(inbox))[0] == 0
    items_dir = cli.workspace / "items"
    new_folder = next(folder for folder in sorted(items_dir.iterdir()) if folder != folders[0])
    document = sample_profile()
    document["analysis"]["name"] = "第二件"
    write(new_folder / "profile.json", document)
    assert cli("approve", new_folder.name[:12])[0] == 0
    assert cli("sync", "--apply")[0] == 0
    assert read(new_folder / "state.json")["owner_id"] == owner

    # And the original item can still be revised after the rebuild.
    draft = read(folders[0] / "profile.json")
    draft["analysis"]["aesthetics"]["premium_look"]["value"] = 91
    write(folders[0] / "profile.json", draft)
    assert cli("prepare-revision", folders[0].name[:12])[0] == 0
    code, out = cli("revise", folders[0].name[:12], "--apply")
    assert code == 0 and "Revised extension profile" in out, out
    assert read(folders[0] / "state.json")["approved_hash"] != before["approved_hash"]


def test_reset_refuses_a_directory_without_a_binding(cli):
    data_dir = cli.workspace / "pglite-data"
    (data_dir / "base").mkdir(parents=True)
    (data_dir / "PG_VERSION").write_text("19", encoding="utf-8")
    code, out = cli("db", "reset", "--yes")
    assert code == 1 and "never initialised" in out and data_dir.exists()
