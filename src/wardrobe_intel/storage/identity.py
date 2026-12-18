"""Workspace identity: the standalone owner, and which database belongs to which workspace.

The embedded database holds exactly one owner UUID, and every staged item
records the owner it was imported as. If a reset or a rebuild silently changed
that UUID, previously synced items could no longer be revised ("owner
mismatch") — the reviewer reproduced exactly that in v0.2.0.

Two files make the identity durable:

* ``<workspace>/workspace.json`` -- ``{"schema": 1, "workspace_id": ...,
  "standalone_owner": ...}``. It lives in the workspace, so it survives
  ``db reset`` and ``db rebuild`` and travels with the staged items.
* ``<data-dir>.wardrobe-intelligence.json`` -- a binding file written *next to*
  the data directory, stating which workspace owns that database. ``db reset``
  refuses to delete a data directory without a matching binding, and a command
  pointed at another workspace's data directory refuses to adopt it.

Neither file holds secrets; both are plain JSON and safe to back up together
with the workspace.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from wardrobe_intel.staging import read, write

SCHEMA = 1
WORKSPACE_FILE = "workspace.json"
MARKER_SUFFIX = ".wardrobe-intelligence.json"


@dataclass(frozen=True)
class WorkspaceIdentity:
    """The durable identity of one workspace."""

    workspace_id: str
    standalone_owner: str | None = None


class IdentityError(RuntimeError):
    """The workspace or data directory belongs to something else, or is unreadable."""


def workspace_file(workspace: Path) -> Path:
    return Path(workspace) / WORKSPACE_FILE


def marker_file(data_dir: Path) -> Path:
    """Binding file that sits next to (not inside) a persistent data directory."""
    return Path(str(data_dir) + MARKER_SUFFIX)


def _as_uuid(value: object, label: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise IdentityError(f"{label} in {WORKSPACE_FILE} is not a UUID") from exc


def load(workspace: Path) -> WorkspaceIdentity | None:
    """The workspace identity, or ``None`` when the workspace was never initialised."""
    path = workspace_file(workspace)
    if not path.is_file():
        return None
    try:
        document = read(path)
    except (OSError, ValueError) as exc:
        raise IdentityError(f"{path} is unreadable: {exc}") from exc
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise IdentityError(f"{path} is not a workspace identity file this version understands")
    return WorkspaceIdentity(
        workspace_id=_as_uuid(document.get("workspace_id"), "workspace_id"),
        standalone_owner=(
            _as_uuid(document["standalone_owner"], "standalone_owner")
            if document.get("standalone_owner")
            else None
        ),
    )


def save(workspace: Path, identity: WorkspaceIdentity) -> None:
    write(
        workspace_file(workspace),
        {
            "schema": SCHEMA,
            "workspace_id": identity.workspace_id,
            "standalone_owner": identity.standalone_owner,
        },
    )


def bind(workspace: Path, data_dir: Path | None, owner: str) -> WorkspaceIdentity:
    """Create or refresh the identity and bind ``data_dir`` to this workspace.

    ``owner`` is the owner the database currently holds. A workspace without an
    identity adopts it; a workspace that already has one must match, otherwise
    two different databases would be silently mixed.
    """
    identity = load(workspace)
    if identity is None:
        identity = WorkspaceIdentity(workspace_id=str(uuid.uuid4()), standalone_owner=owner)
    elif identity.standalone_owner is None:
        identity = WorkspaceIdentity(identity.workspace_id, owner)
    elif identity.standalone_owner != owner:
        raise IdentityError(
            f"the database's owner {owner} does not match this workspace's owner "
            f"{identity.standalone_owner}; one of the two was reset or replaced. "
            "Run `db reset` and `db rebuild` in this workspace to adopt its identity, "
            "or point PGLITE_DATA_DIR at the database that belongs here."
        )
    save(workspace, identity)
    if data_dir is not None:
        marker = marker_file(data_dir)
        if marker.is_file():
            existing = read(marker)
            bound = existing.get("workspace_id") if isinstance(existing, dict) else "unreadable"
            if bound != identity.workspace_id:
                raise IdentityError(
                    f"{data_dir} is bound to another workspace ({bound}); "
                    "use its own workspace, or reset it there"
                )
        write(
            marker,
            {
                "schema": SCHEMA,
                "workspace_id": identity.workspace_id,
                "owner_id": owner,
                "data_dir": str(Path(data_dir).resolve()),
            },
        )
    return identity


def require_binding(workspace: Path, data_dir: Path) -> WorkspaceIdentity:
    """Fail unless ``data_dir`` is bound to this workspace; used before deleting it."""
    identity = load(workspace)
    if identity is None:
        raise IdentityError(
            f"{workspace_file(workspace)} does not exist: this workspace was never initialised. "
            "Refusing to delete anything; run `db status` once to bind an existing database."
        )
    marker = marker_file(data_dir)
    if not marker.is_file():
        raise IdentityError(
            f"{marker} is missing: {data_dir} was not created by, or adopted for, this project. "
            "Refusing to delete it."
        )
    document = read(marker)
    if not isinstance(document, dict) or document.get("workspace_id") != identity.workspace_id:
        raise IdentityError(f"{data_dir} is bound to another workspace; refusing to delete it here")
    return identity
