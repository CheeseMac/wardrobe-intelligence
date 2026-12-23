"""Command line entry point (``wardrobe-intel``).

Parsing and dispatch only; the behaviour lives in :mod:`wardrobe_intel.workflow`
and :mod:`wardrobe_intel.dbtools`. Errors are reported as one line on stderr
without leaking credentials, URLs or DSNs (see ``workflow.info_error``).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from wardrobe_intel import backup as backup_module
from wardrobe_intel import dbtools
from wardrobe_intel.staging import lock, records
from wardrobe_intel.storage import BACKENDS, DEFAULT_SERVE_PORT, DatabaseConfig
from wardrobe_intel.workflow import (
    add_evidence,
    analyze,
    approve_next,
    approve_one,
    attach,
    each,
    export,
    info_error,
    link_one,
    migrate,
    prepare_revision,
    reanalyze,
    rebuild,
    resolve_attachment,
    resolve_native,
    revise_one,
    stage,
    status,
    sync,
)

WORKSPACE_DEFAULT = Path(".wardrobe")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wardrobe-intel",
        description=(
            "Review-first wardrobe intelligence: stage garment photos, analyse them with a "
            "vision model, approve the profiles and keep them in a queryable wardrobe database."
        ),
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=WORKSPACE_DEFAULT,
        help=(
            "private workspace directory holding staged items (default: ./.wardrobe, "
            "already excluded by .gitignore)"
        ),
    )
    parser.add_argument(
        "--db-backend",
        choices=BACKENDS,
        help="override DB_BACKEND for this run (pglite = embedded database, postgres = Wardrowbe)",
    )
    commands = parser.add_subparsers(dest="cmd", required=True)

    item = commands.add_parser("stage", help="import garment photos from a directory")
    item.add_argument("inbox", type=Path)

    item = commands.add_parser("analyze", help="draft profiles with the configured vision model")
    item.add_argument("ids", nargs="*", help="staged item key prefixes (default: all)")
    item.add_argument("--redo", action="store_true", help="re-analyse unreviewed drafts")

    commands.add_parser("status", help="list staged items and their phase")

    item = commands.add_parser("approve", help="freeze reviewed drafts as approved snapshots")
    item.add_argument("ids", nargs="+")
    item.add_argument("--allow-unknown", action="store_true")

    item = commands.add_parser("prepare-revision", help="freeze an edited draft of a synced item")
    item.add_argument("id")
    item.add_argument("--allow-unknown", action="store_true")

    item = commands.add_parser("revise", help="preview, or commit with --apply, a pending revision")
    item.add_argument("id")
    item.add_argument("--apply", action="store_true")

    item = commands.add_parser("resolve-native", help="mark synced after manual reconciliation")
    item.add_argument("id")
    item.add_argument("--confirmed", action="store_true", required=True)

    item = commands.add_parser("link", help="bind an approved profile to an existing item id")
    item.add_argument("id")
    item.add_argument("item_id")

    item = commands.add_parser("sync", help="plan, or perform with --apply, the import")
    item.add_argument("ids", nargs="*")
    item.add_argument("--apply", action="store_true")
    item.add_argument("--trust-api-contract", action="store_true")
    item.add_argument("--resume-native", action="store_true")
    item.add_argument("--patch-existing", action="store_true")

    item = commands.add_parser("export", help="write a review CSV")
    item.add_argument("output", type=Path)

    item = commands.add_parser("attach", help="upload evidence photos to the native item")
    item.add_argument("id")
    item.add_argument("roles", nargs="+")
    item.add_argument("--apply", action="store_true")

    item = commands.add_parser("evidence", help="add a back/detail/label/care photo to an item")
    item.add_argument("id")
    item.add_argument("role", choices=["back", "detail", "label", "care"])
    item.add_argument("photo", type=Path)

    item = commands.add_parser("reanalyze", help="draft a new version of a synced item")
    item.add_argument("id")

    item = commands.add_parser("approve-next", help="approve the next draft as a new revision")
    item.add_argument("id")
    item.add_argument("--apply", action="store_true")

    item = commands.add_parser("resolve-attachment", help="reconcile an uncertain attachment")
    item.add_argument("id")
    item.add_argument("role")
    outcome = item.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--uploaded", action="store_true")
    outcome.add_argument("--not-uploaded", action="store_true")

    item = commands.add_parser("web", help="serve the local wardrobe web app")
    item.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    item.add_argument("--port", type=int, default=8765)

    web_user = commands.add_parser("web-user", help="manage the single web login")
    user_commands = web_user.add_subparsers(dest="user_cmd", required=True)
    item = user_commands.add_parser("set", help="set (or replace) the login username and password")
    item.add_argument("username")
    item.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first line of stdin (for scripts)",
    )
    user_commands.add_parser("status", help="show whether a web login is configured")
    user_commands.add_parser("clear", help="remove the web login (token login keeps working)")

    item = commands.add_parser("backup", help="write a full backup bundle (zip)")
    item.add_argument("output", type=Path)

    item = commands.add_parser("restore", help="restore a backup bundle into a new directory")
    item.add_argument("bundle", type=Path)
    item.add_argument("--to", dest="target", type=Path, required=True)

    item = commands.add_parser(
        "migrate",
        help="move a standalone workspace into the attached Wardrowbe wardrobe",
    )
    item.add_argument("ids", nargs="*", help="staged item key prefixes (default: all)")
    item.add_argument(
        "--apply",
        action="store_true",
        help="perform the migration (default: print the plan only)",
    )

    database = commands.add_parser("db", help="inspect and maintain the wardrobe database")
    database_commands = database.add_subparsers(dest="db_cmd", required=True)
    database_commands.add_parser("install", help="install the embedded database host (npm ci)")
    database_commands.add_parser("status", help="backend, migrations, owner and row counts")

    item = database_commands.add_parser("migrate", help="apply pending migrations")
    item.add_argument("--url", help="administrator DSN (attached mode only)")

    item = database_commands.add_parser("serve", help="keep the embedded database running")
    item.add_argument(
        "--port", type=int, help=f"loopback port (default: PGLITE_PORT or {DEFAULT_SERVE_PORT})"
    )

    item = database_commands.add_parser("query", help="run SQL (read-only unless --write)")
    item.add_argument("sql")
    item.add_argument("--write", action="store_true")
    item.add_argument("--json", action="store_true", help="print rows as JSON")

    item = database_commands.add_parser("catalog", help="search the catalog view")
    item.add_argument("--style", help="style tag, e.g. old_money")
    item.add_argument("--style-min", type=int, default=70, help="minimum style affinity")
    item.add_argument("--temp", type=float, help="temperature in °C the items must suit")
    item.add_argument("--maturity-min", type=int)
    item.add_argument("--maturity-max", type=int)
    item.add_argument("--hardness-max", type=int, help="maximum visual hardness")
    item.add_argument("--premium-min", type=int, help="minimum premium look")
    item.add_argument(
        "--include-unavailable", action="store_true", help="include archived / needs-wash"
    )
    item.add_argument("--limit", type=int, default=500)
    item.add_argument("--json", action="store_true", help="print rows as JSON")

    database_commands.add_parser(
        "rebuild", help="restore database content from the workspace's approved snapshots"
    )
    item = database_commands.add_parser("reset", help="delete the embedded database")
    item.add_argument(
        "--yes", action="store_true", help="required confirmation; workspace files are kept"
    )
    return parser


def _config(args: argparse.Namespace, workspace: Path) -> DatabaseConfig:
    return DatabaseConfig.for_workspace(workspace, backend=args.db_backend)


def _run_items(args: argparse.Namespace, workspace: Path, config: DatabaseConfig) -> int:
    """Dispatch of the per-item import commands (same order as ``--help``)."""
    if args.cmd == "status":
        status(workspace)
        return 0
    if args.cmd == "export":
        export(workspace, args.output)
        return 0
    with lock(workspace):
        if args.cmd == "stage":
            return stage(workspace, args.inbox)
        if args.cmd == "analyze":
            return analyze(workspace, args.ids, args.redo)
        if args.cmd == "approve":
            return each(workspace, args.ids, lambda f: approve_one(f, args.allow_unknown))
        if args.cmd == "prepare-revision":
            prepare_revision(records(workspace, [args.id])[0], args.allow_unknown)
            return 0
        if args.cmd == "revise":
            revise_one(records(workspace, [args.id])[0], args.apply, config)
            return 0
        if args.cmd == "resolve-native":
            resolve_native(records(workspace, [args.id])[0], config)
            return 0
        if args.cmd == "link":
            link_one(records(workspace, [args.id])[0], args.item_id)
            return 0
        if args.cmd == "sync":
            return sync(
                workspace,
                args.ids,
                args.apply,
                args.trust_api_contract,
                args.resume_native,
                args.patch_existing,
                config,
            )
        if args.cmd == "attach":
            return attach(workspace, [args.id], args.roles, args.apply, config)
        if args.cmd == "resolve-attachment":
            resolve_attachment(workspace, args.id, args.role, args.uploaded)
            return 0
        if args.cmd == "migrate":
            return migrate(workspace, args.ids, args.apply, config)
        if args.cmd == "backup":
            path = backup_module.write_bundle(workspace, args.output, config)
            print("Backup written to", path)
            return 0
        if args.cmd == "restore":
            summary = backup_module.restore_bundle(args.bundle, args.target)
            print(
                f"Restored {summary['items']} items, {summary['profiles']} profiles, "
                f"{summary['revisions']} revisions into {summary['target']}"
            )
            return 0
        if args.cmd == "evidence":
            add_evidence(records(workspace, [args.id])[0], args.role, args.photo)
            return 0
        if args.cmd == "reanalyze":
            return reanalyze(workspace, args.id)
        if args.cmd == "approve-next":
            approve_next(records(workspace, [args.id])[0], args.apply, config)
            return 0
    raise AssertionError(f"unhandled command {args.cmd}")


def _run_db(args: argparse.Namespace, workspace: Path, config: DatabaseConfig) -> int:
    """Dispatch of ``wardrobe-intel db ...``."""
    command = args.db_cmd
    if command == "install":
        return dbtools.install_host()
    if command == "status":
        return dbtools.status(workspace, config)
    if command == "serve":
        port = args.port or (config.pglite_port or DEFAULT_SERVE_PORT)
        return dbtools.serve(replace(config, pglite_port=port))
    if command == "query":
        return dbtools.query(config, args.sql, write=args.write, as_json=args.json)
    if command == "catalog":
        return dbtools.catalog(
            config,
            as_json=args.json,
            style=args.style,
            style_min=args.style_min,
            temp_c=args.temp,
            maturity_min=args.maturity_min,
            maturity_max=args.maturity_max,
            hardness_max=args.hardness_max,
            premium_min=args.premium_min,
            include_unavailable=args.include_unavailable,
            limit=args.limit,
        )
    with lock(workspace):  # commands below write or delete
        if command == "migrate":
            return dbtools.migrate(config, args.url)
        if command == "rebuild":
            return rebuild(workspace, config)
        if command == "reset":
            return dbtools.reset(config, assume_yes=args.yes, workspace=workspace)
    raise AssertionError(f"unhandled db command {command}")


def _run_web_user(args: argparse.Namespace, workspace: Path) -> int:
    from wardrobe_intel.web import auth

    if args.user_cmd == "status":
        configured = auth.load_auth(workspace)
        if configured:
            print(
                f"web 用户：{configured['username']}（已设置密码，更新于"
                f" {configured.get('updated_at', '未知')}；文件 {auth.auth_path(workspace)}）"
            )
        else:
            print(f"未设置 web 用户：登录只能使用访问令牌（{workspace / 'web-token'}）。")
        return 0
    if args.user_cmd == "clear":
        removed = auth.clear_user(workspace)
        print(
            "已移除 web 登录；现在未设置密码登录，访问令牌仍然有效。"
            if removed
            else "本来就没有设置 web 登录。"
        )
        return 0
    if args.user_cmd == "set":
        try:
            if args.password_stdin:
                password = sys.stdin.readline().rstrip("\r\n")
            else:
                password = getpass.getpass(f"为 {args.username} 设置登录密码（至少 8 位）: ")
                if getpass.getpass("再输入一次: ") != password:
                    print("ERROR: 两次输入的密码不一致", file=sys.stderr)
                    return 1
            auth.set_user(workspace, args.username, password)
        except auth.AuthError as error:
            print("ERROR:", error, file=sys.stderr)
            return 1
        print(f"已设置 web 用户 {args.username}；密码哈希保存在 {auth.auth_path(workspace)}")
        return 0
    raise AssertionError(f"unhandled web-user command {args.user_cmd}")


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    workspace = args.workspace
    if args.cmd == "web":
        from wardrobe_intel.web import run as run_web

        run_web(workspace, host=args.host, port=args.port)
        return 0
    if args.cmd == "web-user":
        return _run_web_user(args, workspace)
    try:
        config = _config(args, workspace)
        if args.cmd == "db":
            return _run_db(args, workspace, config)
        return _run_items(args, workspace, config)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as error:
        print("ERROR:", info_error(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
