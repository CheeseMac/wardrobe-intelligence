"""Command line: parsing, dispatch and the guards that need no database."""

import io

import pytest

from wardrobe_intel import workflow
from wardrobe_intel.cli import build_parser, main
from wardrobe_intel.staging import read


def test_every_command_is_listed(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--help"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    for command in [
        "stage",
        "analyze",
        "status",
        "approve",
        "prepare-revision",
        "revise",
        "resolve-native",
        "link",
        "sync",
        "export",
        "attach",
        "resolve-attachment",
        "migrate",
        "db",
        "web-user",
    ]:
        assert command in out
    with pytest.raises(SystemExit) as info:
        main(["db", "--help"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    for command in [
        "install",
        "status",
        "migrate",
        "serve",
        "query",
        "catalog",
        "rebuild",
        "reset",
    ]:
        assert command in out


def test_db_backend_must_be_known():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--db-backend", "mysql", "status"])


def test_status_export_and_approve(staged, tmp_path, capsys):
    folder, _ = staged()
    workspace = folder.parents[1]
    assert main(["--workspace", str(workspace), "status"]) == 0
    assert "staged" in capsys.readouterr().out
    assert main(["--workspace", str(workspace), "approve", folder.name[:12]]) == 0
    assert read(folder / "state.json")["phase"] == "approved"
    out = tmp_path / "out" / "review.csv"
    assert main(["--workspace", str(workspace), "export", str(out)]) == 0
    assert (
        out.read_text(encoding="utf-8-sig").splitlines()[0].startswith("source_key,item_id,phase")
    )


def test_sync_plan_never_opens_a_database(staged, monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise AssertionError("a plan must not open a database session")

    monkeypatch.setattr(workflow, "open_session", refuse)
    folder, _ = staged()
    workspace = folder.parents[1]
    approve = main(["--workspace", str(workspace), "approve", folder.name])
    assert approve == 0
    assert main(["--workspace", str(workspace), "sync"]) == 0
    assert "PLAN" in capsys.readouterr().out
    assert read(folder / "state.json")["phase"] == "approved"


def test_errors_are_reported_without_a_traceback(staged, capsys):
    folder, _ = staged()
    workspace = str(folder.parents[1])
    assert main(["--workspace", workspace, "approve", "not-hex"]) == 1
    error = capsys.readouterr().err
    assert error.startswith("ERROR: ") and error.count("\n") == 1
    assert "hexadecimal" in error
    assert main(["--workspace", workspace, "approve", "abc"]) == 1
    assert "ERROR: missing or ambiguous id" in capsys.readouterr().err


def test_stale_workspace_lock_is_reported(tmp_path, capsys):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".write-lock").write_text("0")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    assert main(["--workspace", str(workspace), "stage", str(inbox)]) == 1
    assert "workspace locked" in capsys.readouterr().err


def test_postgres_backend_needs_a_url(tmp_path, capsys):
    assert (
        main(["--workspace", str(tmp_path / "ws"), "--db-backend", "postgres", "db", "status"]) == 1
    )
    assert "DATABASE_URL is required" in capsys.readouterr().err
    assert (
        main(["--workspace", str(tmp_path / "ws"), "--db-backend", "postgres", "db", "serve"]) == 1
    )
    assert "only applies to the embedded database" in capsys.readouterr().err


def test_db_reset_needs_confirmation_and_a_binding(tmp_path, capsys):
    import json
    import uuid

    workspace = tmp_path / "ws"
    data_dir = workspace / "pglite-data"
    data_dir.mkdir(parents=True)
    (data_dir / "PG_VERSION").write_text("19")
    (data_dir / "base").mkdir()
    (data_dir / "base" / "keepme").write_text("data")

    assert main(["--workspace", str(workspace), "db", "reset"]) == 1
    assert "Refusing to delete" in capsys.readouterr().out and data_dir.exists()

    # Without a workspace identity nothing may be deleted, even with --yes.
    assert main(["--workspace", str(workspace), "db", "reset", "--yes"]) == 1
    assert "never initialised" in capsys.readouterr().err and data_dir.exists()

    # With an identity but no binding file next to the data directory: still refused.
    workspace_id = str(uuid.uuid4())
    workspace.mkdir(exist_ok=True)
    (workspace / "workspace.json").write_text(
        json.dumps({"schema": 1, "workspace_id": workspace_id, "standalone_owner": None}),
        encoding="utf-8",
    )
    assert main(["--workspace", str(workspace), "db", "reset", "--yes"]) == 1
    assert "was not created by" in capsys.readouterr().err and data_dir.exists()

    # A binding that belongs to another workspace is refused as well.
    (data_dir.parent / (data_dir.name + ".wardrobe-intelligence.json")).write_text(
        json.dumps({"schema": 1, "workspace_id": str(uuid.uuid4())}), encoding="utf-8"
    )
    assert main(["--workspace", str(workspace), "db", "reset", "--yes"]) == 1
    assert "another workspace" in capsys.readouterr().err and data_dir.exists()

    # Bound correctly, but the directory is not a PGlite data directory.
    (data_dir.parent / (data_dir.name + ".wardrobe-intelligence.json")).write_text(
        json.dumps({"schema": 1, "workspace_id": workspace_id}), encoding="utf-8"
    )
    (data_dir / "PG_VERSION").unlink()
    assert main(["--workspace", str(workspace), "db", "reset", "--yes"]) == 1
    assert "not a PGlite data directory" in capsys.readouterr().err and data_dir.exists()

    (data_dir / "PG_VERSION").write_text("19")
    assert main(["--workspace", str(workspace), "db", "reset", "--yes"]) == 0
    assert not data_dir.exists() and workspace.exists()  # the workspace itself survives
    assert (workspace / "workspace.json").exists()  # the identity survives for a rebuild
    assert not (data_dir.parent / (data_dir.name + ".wardrobe-intelligence.json")).exists()


def test_invalid_port_is_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PGLITE_PORT", "70000")
    assert main(["--workspace", str(tmp_path / "ws"), "db", "status"]) == 1
    assert "PGLITE_PORT" in capsys.readouterr().err


def test_web_user_set_status_and_clear(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    assert main(["--workspace", str(workspace), "web-user", "status"]) == 0
    assert "未设置" in capsys.readouterr().out

    monkeypatch.setattr("sys.stdin", io.StringIO("a-strong-password\n"))
    assert main(["--workspace", str(workspace), "web-user", "set", "msh", "--password-stdin"]) == 0
    stored = (workspace / "web-auth.json").read_text(encoding="utf-8")
    assert "a-strong-password" not in stored and '"username": "msh"' in stored

    assert main(["--workspace", str(workspace), "web-user", "status"]) == 0
    assert "msh" in capsys.readouterr().out
    assert main(["--workspace", str(workspace), "web-user", "clear"]) == 0
    assert not (workspace / "web-auth.json").exists()
    assert "未设置" in capsys.readouterr().out


def test_web_user_rejects_a_short_password(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert main(["--workspace", str(workspace), "web-user", "set", "msh", "--password-stdin"]) == 1
    assert "至少" in capsys.readouterr().err
    assert not (workspace / "web-auth.json").exists()
