"""Use cases of the importer, one state machine per staged garment.

The flow is review-first and failure is a state, not lost data::

    stage      photos grouped, de-EXIF'd, hashed and recorded locally
    analyze    multimodal model drafts profile.json (raw response kept privately)
    approve    a person confirms the draft -> immutable approved.json snapshot
    sync       item registered (Wardrowbe API or local stand-in), profile stored,
               reviewed projection patched, state synced
    prepare-revision / revise
               later edits become a new revision (compare-and-swap, history kept)

Every write to a remote or shared system is preceded by persisting the intent
and followed by persisting the outcome, so an interrupted run can be resumed
without duplicating items or overwriting reviewed data.

Functions take the item registry and profile store as arguments (``api`` and
``store``); :func:`wardrobe_intel.session.open_session` builds the pair for the
configured backend.
"""

from __future__ import annotations

import csv
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from wardrobe_intel.models import Profile
from wardrobe_intel.rules import derive
from wardrobe_intel.session import open_session
from wardrobe_intel.staging import (
    digest,
    discover_entry,
    hash_file,
    normalize,
    photo_paths,
    read,
    records,
    stage_one,
    write,
)
from wardrobe_intel.storage import STANDALONE, DatabaseConfig
from wardrobe_intel.vision import VisionClient
from wardrobe_intel.wardrowbe import WardrowbeClient, native_payload

PROMPT_VERSION = "vision-v1"


def now() -> str:
    return datetime.now(UTC).isoformat()


def validate_profile(path: Path) -> Profile:
    return Profile.model_validate(read(path))


def info_error(error: BaseException) -> str:
    """One line describing ``error`` for the console, without leaking secrets.

    Never prints HTTP request bodies, response bodies, credentials, URLs or DSNs.
    """
    import httpx
    from pydantic import ValidationError

    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code} (inspect private server/provider logs)"
    if isinstance(error, httpx.HTTPError):
        return type(error).__name__ + ": network/transport failure"
    if isinstance(error, ValidationError):
        return f"{error.error_count()} validation errors: " + ", ".join(
            ".".join(map(str, item["loc"])) for item in error.errors()
        )
    if isinstance(error, KeyError):
        return "missing field or environment variable: " + str(error)
    if type(error).__module__.startswith("psycopg"):
        return type(error).__name__ + ": PostgreSQL operation failed; check private logs"
    return str(error)


def each(w: Path, ids, func) -> int:
    """Run ``func`` for each selected staged item; one failure does not stop the rest."""
    failed = 0
    folders = records(w, ids)
    if not folders:
        print("No staged items.")
    for folder in folders:
        try:
            func(folder)
        except Exception as error:
            failed += 1
            print(folder.name[:12], "ERROR:", info_error(error), file=sys.stderr)
    return 1 if failed else 0


def stage(w: Path, inbox: Path) -> int:
    """Import every garment found in ``inbox`` into the workspace."""
    errors = 0
    for entry in sorted(inbox.iterdir()):
        try:
            result = discover_entry(entry)
            if not result:
                continue
            label, photos = result
            key, created = stage_one(w, label, photos)
            print(key[:12], "staged" if created else "already staged", label)
        except Exception as error:
            errors += 1
            print(entry.name, "ERROR:", info_error(error), file=sys.stderr)
    return int(bool(errors))


def analyze(w: Path, ids, redo: bool = False) -> int:
    """Draft ``profile.json`` for staged items that have none yet."""
    client = VisionClient.from_env()

    def one(folder: Path) -> None:
        state = read(folder / "state.json")
        if state["approved_hash"] or state["item_id"]:
            print(folder.name[:12], "protected reviewed/linked item; skipped")
            return
        path = folder / "profile.json"
        if path.exists():
            if not redo:
                print(folder.name[:12], "draft exists; skipped")
                return
            # preserve a human-edited draft before reanalysis
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
            write(folder / f"draft-backup-{stamp}.json", read(path))
        analysis, raw = client.analyze(photo_paths(folder, state))
        write(
            folder / "raw_ai.json",
            {"model": client.model, "prompt_version": PROMPT_VERSION, "response": raw},
        )
        write(path, Profile(analysis=analysis).model_dump(mode="json"))
        state.update(
            phase="draft",
            analysis_meta={
                "model": client.model,
                "prompt_version": PROMPT_VERSION,
                "analyzed_at": now(),
            },
        )
        write(folder / "state.json", state)
        print(folder.name[:12], "draft ready:", analysis.name)

    try:
        return each(w, ids, one)
    finally:
        client.close()


def build_doc(folder: Path, state, allow_unknown: bool = False) -> dict:
    """The approved document: profile, rule-derived facts, photo manifest, native projection."""
    profile = validate_profile(folder / "profile.json")
    photo_paths(folder, state)
    analysis, review = profile.analysis, profile.review
    if analysis.category == "unknown" and not allow_unknown:
        raise ValueError(
            "unknown category: correct draft or explicitly --allow-unknown after review"
        )
    if review.composition_verified and "label" not in state["photos"]:
        raise ValueError("verified composition requires staged label photo")
    if review.care_label_verified and not ({"label", "care"} & state["photos"].keys()):
        raise ValueError("verified care requires staged label/care photo")
    if review.brand_size_verified and "label" not in state["photos"]:
        raise ValueError("verified brand/size requires staged label photo")
    for field, evidence in _evidences(analysis):
        if evidence.photo_role is not None and evidence.photo_role not in state["photos"]:
            raise ValueError(
                f"{field}: evidence refers to a '{evidence.photo_role}' photo that was not staged"
            )
    derived = derive(profile)
    return {
        "profile": profile.model_dump(mode="json"),
        "derived": derived,
        "photos": state["photos"],
        "provenance": state.get(
            "analysis_meta", {"model": None, "prompt_version": None, "source": "manual"}
        ),
        "native_payload": native_payload(profile, derived),
    }


def _evidences(analysis):
    """Every judgement in an analysis that is allowed to point at a photo."""
    yield "category", analysis.category_evidence
    yield "thickness", analysis.thickness_evidence
    yield "material.guess", analysis.material.guess_evidence
    for name, axis in analysis.aesthetics:
        yield f"aesthetics.{name}", axis.evidence
    for index, tag in enumerate(analysis.styles):
        yield f"styles[{index}]", tag.evidence


def approve_one(folder: Path, allow_unknown: bool = False) -> None:
    """Validate the reviewed draft and freeze it into the approved snapshot."""
    state = read(folder / "state.json")
    if state["item_id"] or state["phase"] in {
        "uploading",
        "profile_saved",
        "native_patch_pending",
        "synced",
    }:
        raise ValueError("import started; use prepare-revision after sync")
    doc = build_doc(folder, state, allow_unknown)
    write(folder / "approved.json", doc)
    state.update(approved_hash=digest(doc), phase="approved")
    write(folder / "state.json", state)
    flags = ", ".join(doc["derived"]["review_flags"]) or "none"
    print(folder.name[:12], "approved; remaining unknowns:", flags)


def prepare_revision(folder: Path, allow_unknown: bool = False) -> None:
    """Freeze an edited draft of an already synced item into a pending revision."""
    state = read(folder / "state.json")
    pending = folder / "revision-pending.json"
    if state["phase"] != "synced" or not state["item_id"] or not state.get("owner_id"):
        raise ValueError("complete initial sync first")
    if pending.exists():
        raise ValueError("pending revision exists; finish or reconcile it first")
    if digest(read(folder / "approved.json")) != state["approved_hash"]:
        raise ValueError("local approved snapshot mismatch")
    doc = build_doc(folder, state, allow_unknown)
    new_hash = digest(doc)
    if new_hash == state["approved_hash"]:
        print("No changes")
        return
    write(pending, {"expected_hash": state["approved_hash"], "new_hash": new_hash, "document": doc})
    print("Revision prepared. Run revise to preview; --apply to commit.")


def revise_one(folder: Path, apply: bool = False, config: DatabaseConfig | None = None) -> None:
    """Preview (default) or commit the pending revision of one item."""
    state = read(folder / "state.json")
    pending = folder / "revision-pending.json"
    revision = read(pending)
    doc = revision["document"]
    if digest(doc) != revision["new_hash"] or (
        validate_profile(folder / "profile.json").model_dump(mode="json") != doc["profile"]
    ):
        raise ValueError("pending revision or edited draft changed; reconcile")
    photo_paths(folder, state)
    if doc["photos"] != state["photos"]:
        raise ValueError("photo manifest mismatch")
    if state["approved_hash"] == revision["new_hash"]:
        if digest(read(folder / "approved.json")) != revision["new_hash"]:
            raise ValueError("snapshot mismatch")
        if apply:
            pending.unlink()
        print("Revision already completed")
        return
    if state["approved_hash"] != revision["expected_hash"] or state["phase"] != "synced":
        raise ValueError("local revision conflict")
    if not apply:
        print("PLAN revision", revision["expected_hash"][:12], "->", revision["new_hash"][:12])
        print(
            "Extension only; proposed native metadata:",
            json.dumps(doc["native_payload"], ensure_ascii=False),
        )
        return
    with open_session(_config_for(folder, config), workspace=folder.parents[1]) as session:
        api = session.items
        api.verify_owner()
        if api.owner != state["owner_id"]:
            raise ValueError("owner mismatch")
        api.get(state["item_id"])
        session.store.revise(
            state["item_id"],
            state["source_key"],
            revision["expected_hash"],
            revision["new_hash"],
            doc,
        )
        write(folder / "approved.json", doc)
        state["approved_hash"] = revision["new_hash"]
        state["revised_at"] = now()
        write(folder / "state.json", state)
        pending.unlink()
        print("Revised extension profile. Native fields intentionally unchanged.")


def resolve_native(folder: Path, config: DatabaseConfig | None = None) -> None:
    """Mark an item synced after a person reconciled the native item by hand."""
    state = read(folder / "state.json")
    if state["phase"] != "native_patch_pending":
        raise ValueError("only pending native PATCH can be resolved")
    doc = approved(folder, state)
    with open_session(_config_for(folder, config), workspace=folder.parents[1]) as session:
        api = session.items
        api.verify_owner()
        if api.owner != state["owner_id"]:
            raise ValueError("owner mismatch")
        api.get(state["item_id"])
        session.store.save(state["item_id"], state["source_key"], state["approved_hash"], doc)
        state.update(
            phase="synced",
            synced_at=now(),
            native_reconciled_manually=True,
            target=session.config.backend,
        )
        write(folder / "state.json", state)
        print("Marked synced after explicit human reconciliation.")


def approved(folder: Path, state) -> dict:
    """Return the approved document after re-checking that nothing reviewed changed since."""
    if not state["approved_hash"]:
        raise ValueError("not approved")
    doc = read(folder / "approved.json")
    if digest(doc) != state["approved_hash"]:
        raise ValueError("approved snapshot changed")
    if validate_profile(folder / "profile.json").model_dump(mode="json") != doc["profile"]:
        raise ValueError("draft changed after approval; reapprove before upload")
    if state["photos"] != doc["photos"]:
        raise ValueError("photo manifest changed after approval")
    photo_paths(folder, state)
    return doc


def link_one(folder: Path, item_id: str) -> None:
    """Bind an approved profile to an item that already exists upstream."""
    state = read(folder / "state.json")
    approved(folder, state)
    if state["phase"] not in {"approved", "uploading"} or state["item_id"]:
        raise ValueError("only an approved or unsuccessful upload with no item ID can link")
    state.update(item_id=str(UUID(item_id)), linked_existing=True, phase="linked")
    write(folder / "state.json", state)
    print("Linked locally. Owner and item verified only on sync --apply.")


def sync_one(
    folder: Path,
    api=None,
    store=None,
    apply: bool = False,
    resume_native: bool = False,
    patch_existing: bool = False,
    target: str | None = None,
) -> None:
    """Move one approved item through upload -> profile -> native patch -> synced."""
    state = read(folder / "state.json")
    if state["phase"] == "synced":
        print(folder.name[:12], "already synced")
        return
    doc = approved(folder, state)
    if not apply:
        native_patch = (
            None if state.get("linked_existing") and not patch_existing else doc["native_payload"]
        )
        print(
            folder.name[:12],
            "PLAN",
            json.dumps(
                {
                    "item_id": state["item_id"],
                    "name": doc["profile"]["analysis"]["name"],
                    "native_patch": native_patch,
                    "profile_hash": state["approved_hash"],
                },
                ensure_ascii=False,
            ),
        )
        return
    if state.get("owner_id") and state["owner_id"] != api.owner:
        raise ValueError("workspace item belongs to another owner")
    state["owner_id"] = api.owner
    write(folder / "state.json", state)
    if not state["item_id"]:
        state["phase"] = "uploading"
        write(folder / "state.json", state)
        # If the process dies after upstream commit, rerunning sends the same idempotency key.
        item_id = api.create(photo_paths(folder, state)["main"], state["source_key"])
        state.update(item_id=item_id, phase="uploaded")
        write(folder / "state.json", state)
    item_id = state["item_id"]
    current = api.get(item_id)
    if current.get("is_archived") or current.get("status") == "archived":
        raise ValueError("archived native item; restore or resolve manually")
    if current.get("status") == "processing":
        raise ValueError("native job in progress; retry after it finishes")
    store.save(item_id, state["source_key"], state["approved_hash"], doc)
    if state["phase"] == "native_patch_pending" and not resume_native:
        raise RuntimeError(
            "previous PATCH outcome uncertain; inspect native item; "
            "use --resume-native only to reapply"
        )
    state["phase"] = "profile_saved"
    write(folder / "state.json", state)
    if not state.get("linked_existing") or patch_existing or resume_native:
        state["phase"] = "native_patch_pending"
        write(folder / "state.json", state)
        api.patch(item_id, doc["native_payload"])
    if target is not None:
        state["target"] = target
    state.update(phase="synced", synced_at=now())
    write(folder / "state.json", state)
    print(folder.name[:12], "synced", item_id)


def sync(
    w: Path,
    ids,
    apply: bool,
    trust_api: bool = False,
    resume_native: bool = False,
    patch_existing: bool = False,
    config: DatabaseConfig | None = None,
) -> int:
    """Plan (default) or perform the sync of approved items."""
    if (resume_native or patch_existing) and len(ids) != 1:
        raise ValueError("unsafe recovery/overwrite requires one explicitly selected item")

    def run_one(folder: Path, api, store, target: str | None = None) -> None:
        if not ids and not read(folder / "state.json")["approved_hash"]:
            print(folder.name[:12], "not approved; skipped")
            return
        sync_one(folder, api, store, apply, resume_native, patch_existing, target)

    if not apply:
        return each(w, ids, lambda folder: run_one(folder, None, None))
    config = config or DatabaseConfig.for_workspace(w)
    with open_session(config, trust_api=trust_api, workspace=w) as session:
        target = session.config.backend
        return each(w, ids, lambda folder: run_one(folder, session.items, session.store, target))


def rebuild(w: Path, config: DatabaseConfig | None = None) -> int:
    """Re-create database content from the workspace's approved snapshots.

    The workspace is the source of truth; the database is an index that can be
    lost, reset or moved. Only items already linked to an item id are rebuilt,
    each from its re-verified approved snapshot. In standalone mode the local
    item row is re-created with its original id and projection; in attached
    mode the native item must still exist and is never modified. Revision
    history is not reconstructed: every rebuilt profile is revision 1.
    """
    with open_session(config or DatabaseConfig.for_workspace(w), workspace=w) as session:
        api, store = session.items, session.store

        def one(folder: Path) -> None:
            state = read(folder / "state.json")
            if not state["item_id"] or not state["approved_hash"]:
                print(folder.name[:12], "not linked to a database item; skipped")
                return
            target = state.get("target")
            if target and target != session.config.backend:
                raise ValueError(
                    f"item was synced to {target}; refusing to rebuild it into "
                    f"{session.config.backend}. Rebuild with that backend, or migrate it first"
                )
            if session.config.backend == STANDALONE:
                expected = api.item_id_for(api.owner, state["source_key"])
                if str(state["item_id"]) != expected:
                    raise ValueError(
                        "recorded item id was not created by this workspace's standalone "
                        "database; refusing to recreate it (migrate or reset the item first)"
                    )
            doc = approved(folder, state)
            if session.config.backend == STANDALONE:
                api.register(state["item_id"], state["source_key"])
            else:
                api.get(state["item_id"])  # must exist and belong to the owner
            store.save(state["item_id"], state["source_key"], state["approved_hash"], doc)
            if session.config.backend == STANDALONE:
                api.patch(state["item_id"], doc["native_payload"])
            state["target"] = session.config.backend
            write(folder / "state.json", state)
            print(folder.name[:12], "rebuilt", state["item_id"])

        return each(w, (), one)


def status(w: Path) -> None:
    for folder in records(w):
        state = read(folder / "state.json")
        print(
            folder.name[:12],
            state["phase"].ljust(20),
            state["label"],
            state["item_id"] or "",
        )


def _is_attached(api, item_id) -> bool:
    """Whether ``item_id`` already exists upstream and belongs to the owner."""
    import httpx

    try:
        api.get(item_id)
    except ValueError:  # owner/id mismatch: not this owner's item
        return False
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 404:
            return False
        raise
    return True


def migrate(
    w: Path,
    ids,
    apply: bool = False,
    config: DatabaseConfig | None = None,
) -> int:
    """Move a standalone workspace's items into the attached Wardrowbe wardrobe.

    Standalone item ids mean nothing upstream, so each item is uploaded again
    under the same idempotency key (``upload_keys``) while keeping its approved
    profile, revisions and staged photos. Preview by default; ``--apply``
    re-homes one item at a time and persists progress after every step, so an
    interrupted run resumes with ``sync``/``migrate`` without duplicating items.

    Skips items that are already attached: either recorded as synced into this
    backend, or whose recorded id exists upstream and belongs to the owner.
    The workspace state is copied to ``state.before-migrate.json`` before the
    first change; the approved snapshot itself is never touched, and nothing is
    deleted from the standalone database.
    """
    config = config or DatabaseConfig.for_workspace(w)
    if config.backend == STANDALONE:
        raise ValueError(
            "migrate moves items to the attached wardrobe; run it with "
            "DB_BACKEND=postgres (or --db-backend postgres)"
        )
    with open_session(config, workspace=w) as session:
        api, store = session.items, session.store

        def one(folder: Path) -> None:
            state = read(folder / "state.json")
            if not state["approved_hash"]:
                print(folder.name[:12], "not approved; skipped")
                return
            if state.get("target") == config.backend:
                print(folder.name[:12], "already migrated; skipped")
                return
            if state["phase"] == "native_patch_pending":
                raise RuntimeError("previous PATCH outcome uncertain; resolve it first")
            doc = approved(folder, state)
            if state["item_id"]:
                stored = None
                attached = _is_attached(api, state["item_id"])
                if attached:
                    stored = store.get(state["item_id"])
                if attached and stored is not None:
                    if digest(stored) != state["approved_hash"]:
                        raise ValueError(
                            "the profile stored upstream differs from this approved "
                            "snapshot; reconcile them before migrating"
                        )
                    if not apply:
                        print(
                            folder.name[:12],
                            "PLAN already migrated (upstream item and profile both present)",
                        )
                        return
                    state["target"] = config.backend
                    state["owner_id"] = api.owner
                    write(folder / "state.json", state)
                    print(folder.name[:12], "already migrated; marked")
                    return
                if attached:
                    # The upload succeeded earlier but the extension profile was
                    # never stored (or the database was rebuilt since). Finish the
                    # sync for the existing item instead of treating it as done.
                    if not apply:
                        print(
                            folder.name[:12],
                            "PLAN finish: store the profile for upstream item",
                            state["item_id"][:8],
                            doc["profile"]["analysis"]["name"],
                        )
                        return
                    backup = folder / "state.before-migrate.json"
                    if not backup.exists():
                        write(backup, state)
                    state.update(phase="approved", owner_id=None, linked_existing=False)
                    state.pop("attachments", None)
                    write(folder / "state.json", state)
                    sync_one(folder, api, store, True, False, False, config.backend)
                    return
                if not apply:
                    print(
                        folder.name[:12],
                        "PLAN re-home: replace standalone id",
                        state["item_id"][:8],
                        "by uploading",
                        doc["profile"]["analysis"]["name"],
                    )
                    return
                backup = folder / "state.before-migrate.json"
                if not backup.exists():
                    write(backup, state)
                state.update(item_id=None, owner_id=None, linked_existing=False, phase="approved")
                state.pop("attachments", None)
                write(folder / "state.json", state)
            elif not apply:
                print(
                    folder.name[:12],
                    "PLAN upload (never synced)",
                    doc["profile"]["analysis"]["name"],
                )
                return
            sync_one(folder, api, store, True, False, False, config.backend)

        return each(w, ids, one)


def export(w: Path, out: Path) -> None:
    """Write a review CSV of all drafts and approved items (a convenience view, not the data)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "source_key",
        "item_id",
        "phase",
        "name",
        "category",
        "slot",
        "colors",
        "material_guess",
        "thickness",
        "maturity",
        "visual_hardness",
        "premium_look",
        "styles",
        "temp_min_c",
        "temp_max_c",
        "care_state",
        "review_flags",
    ]

    def safe(value):
        # Prevent CSV formula injection when opened in spreadsheet software.
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    with out.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for folder in records(w):
            state = read(folder / "state.json")
            if not (folder / "profile.json").exists():
                continue
            profile = validate_profile(folder / "profile.json")
            analysis = profile.analysis
            derived = derive(profile)
            row = {
                "source_key": state["source_key"],
                "item_id": state["item_id"],
                "phase": state["phase"],
                "name": analysis.name,
                "category": analysis.category,
                "slot": analysis.slot,
                "colors": "/".join(color.name for color in analysis.colors),
                "material_guess": "/".join(analysis.material.fiber_guess),
                "thickness": analysis.thickness,
                "maturity": analysis.aesthetics.maturity.value,
                "visual_hardness": analysis.aesthetics.visual_hardness.value,
                "premium_look": analysis.aesthetics.premium_look.value,
                "styles": "/".join(f"{tag.tag}:{tag.affinity}" for tag in analysis.styles),
                "temp_min_c": derived["temperature"]["min_c"],
                "temp_max_c": derived["temperature"]["max_c"],
                "care_state": derived["care"]["state"],
                "review_flags": "/".join(derived["review_flags"]),
            }
            writer.writerow({key: safe(value) for key, value in row.items()})
    print(out)


def attach(w: Path, ids, roles, apply: bool, config: DatabaseConfig | None = None) -> int:
    """Attach staged evidence photos to the native Wardrowbe item (attached mode only)."""
    config = config or DatabaseConfig.for_workspace(w)
    if config.backend == STANDALONE:
        raise ValueError(
            "attach uploads to Wardrowbe; in standalone mode evidence photos stay in the workspace"
        )
    folder = records(w, ids)[0]
    state = read(folder / "state.json")
    if state["phase"] != "synced":
        raise ValueError("sync approved item first")
    photos = photo_paths(folder, state)
    if not roles or any(role == "main" or role not in photos for role in roles):
        raise ValueError("roles must be staged back/detail/label/care photos, not main")
    if not apply:
        print("PLAN attach", roles, "to", state["item_id"])
        return 0
    api = WardrowbeClient.from_env()
    try:
        api.verify_owner()
        if state["owner_id"] != api.owner:
            raise ValueError("owner mismatch")
        api.get(state["item_id"])
        log = state.setdefault("attachments", {})
        for role in roles:
            if log.get(role) == "done":
                continue
            if log.get(role) == "pending":
                raise RuntimeError(
                    "uncertain prior attachment; check Wardrowbe and use resolve-attachment"
                )
            log[role] = "pending"
            write(folder / "state.json", state)
            with photos[role].open("rb") as handle:
                api.json(
                    "POST",
                    f"/api/v1/items/{state['item_id']}/images",
                    files={"image": (role + ".jpg", handle, "image/jpeg")},
                )
            log[role] = "done"
            write(folder / "state.json", state)
            print("attached", role)
        return 0
    finally:
        api.close()


def resolve_attachment(w: Path, item, role: str, uploaded: bool) -> None:
    folder = records(w, [item])[0]
    state = read(folder / "state.json")
    log = state.get("attachments", {})
    if log.get(role) != "pending":
        raise ValueError("only pending attachment can be reconciled")
    if uploaded:
        log[role] = "done"
    else:
        log.pop(role)
    write(folder / "state.json", state)


def _config_for(folder: Path, config: DatabaseConfig | None) -> DatabaseConfig:
    """Config for one item folder: the given one, or resolved for its workspace."""
    return config or DatabaseConfig.for_workspace(folder.parents[1])


# -- evidence photos and new versions -----------------------------------------

EVIDENCE_DIR = "evidence"
EVIDENCE_MANIFEST = "manifest.json"
EVIDENCE_ROLES = ("back", "detail", "label", "care")


def evidence_manifest(folder: Path) -> dict:
    """Evidence photos added after the item was staged, by role."""
    path = folder / EVIDENCE_DIR / EVIDENCE_MANIFEST
    return read(path) if path.exists() else {}


def add_evidence(folder: Path, role: str, source: Path) -> dict:
    """Attach one evidence photo (back/detail/label/care) to an existing item.

    The approved snapshot is untouched: the photo only feeds a new analysis and
    a new pending version, which a person has to approve.
    """
    if role not in EVIDENCE_ROLES:
        raise ValueError("evidence role must be back, detail, label or care")
    state = read(folder / "state.json")
    manifest = evidence_manifest(folder)
    if role in state["photos"] or role in manifest:
        raise ValueError(f"{role} photo already staged for this item")
    destination = folder / EVIDENCE_DIR / f"{role}.jpg"
    destination.parent.mkdir(parents=True, exist_ok=True)
    normalize(Path(source), destination, role)
    manifest[role] = {
        "original_sha256": hash_file(Path(source)),
        "jpeg_sha256": hash_file(destination),
        "added_at": now(),
    }
    write(folder / EVIDENCE_DIR / EVIDENCE_MANIFEST, manifest)
    return manifest[role]


def merged_photo_manifest(folder: Path, state: dict) -> dict:
    """The staged photos plus any evidence added later, hash-checked."""
    merged = dict(state["photos"])
    for role, record in evidence_manifest(folder).items():
        path = folder / EVIDENCE_DIR / f"{role}.jpg"
        if not path.is_file() or hash_file(path) != record["jpeg_sha256"]:
            raise ValueError(f"evidence photo {role} changed or is missing; re-add it")
        merged[role] = record
    return merged


def analysis_photos(folder: Path, state: dict) -> dict[str, Path]:
    """Every photo the model may look at: staged roles plus evidence."""
    photos = photo_paths(folder, state)
    for role, record in evidence_manifest(folder).items():
        path = folder / EVIDENCE_DIR / f"{role}.jpg"
        if not path.is_file() or hash_file(path) != record["jpeg_sha256"]:
            raise ValueError(f"evidence photo {role} changed or is missing; re-add it")
        photos[role] = path
    return photos


def reanalyze(w: Path, key: str) -> int:
    """Analyse an approved item again into ``profile.next.json`` (never overwrites approval)."""
    folder = records(w, [key])[0]
    state = read(folder / "state.json")
    if not state.get("approved_hash"):
        raise ValueError("approve the item first; re-analysis creates a new version")
    client = VisionClient.from_env()
    try:
        analysis, raw = client.analyze(analysis_photos(folder, state))
        usage = getattr(client, "last_usage", None)
    finally:
        client.close()
    write(
        folder / "raw_ai_next.json",
        {"model": client.model, "prompt_version": PROMPT_VERSION, "response": raw, "usage": usage},
    )
    write(folder / "profile.next.json", Profile(analysis=analysis).model_dump(mode="json"))
    state["analysis_meta_next"] = {
        "model": client.model,
        "prompt_version": PROMPT_VERSION,
        "analyzed_at": now(),
        "usage": usage,
    }
    write(folder / "state.json", state)
    print(folder.name[:12], "next draft ready:", analysis.name)
    return 0


def approve_next(folder: Path, apply: bool = False, config: DatabaseConfig | None = None) -> None:
    """Approve ``profile.next.json`` as a new revision of a synced item."""
    state = read(folder / "state.json")
    if state["phase"] != "synced" or not state["item_id"]:
        raise ValueError("only a synced item can take a new version")
    draft_path = folder / "profile.next.json"
    if not draft_path.is_file():
        raise ValueError("no next draft; re-analyse or save one first")
    profile = Profile.model_validate(read(draft_path))
    if profile.analysis.category == "unknown":
        raise ValueError("unknown category: correct the next draft before approving")
    photos = merged_photo_manifest(folder, state)
    review = profile.review
    if review.composition_verified and "label" not in photos:
        raise ValueError("verified composition requires a staged label photo")
    if review.care_label_verified and not ({"label", "care"} & photos.keys()):
        raise ValueError("verified care requires a staged label/care photo")
    if review.brand_size_verified and "label" not in photos:
        raise ValueError("verified brand/size requires a staged label photo")
    for field, evidence in _evidences(profile.analysis):
        if evidence.photo_role is not None and evidence.photo_role not in photos:
            raise ValueError(
                f"{field}: evidence refers to a '{evidence.photo_role}' photo that was not staged"
            )
    derived = derive(profile)
    doc = {
        "profile": profile.model_dump(mode="json"),
        "derived": derived,
        "photos": photos,
        "provenance": state.get(
            "analysis_meta_next", {"model": None, "prompt_version": None, "source": "manual"}
        ),
        "native_payload": native_payload(profile, derived),
    }
    new_hash = digest(doc)
    expected = state["approved_hash"]
    if new_hash == expected:
        print("No changes")
        return
    if not apply:
        print("PLAN new version", expected[:12], "->", new_hash[:12])
        return
    with open_session(_config_for(folder, config), workspace=folder.parents[1]) as session:
        api = session.items
        api.verify_owner()
        if api.owner != state["owner_id"]:
            raise ValueError("owner mismatch")
        api.get(state["item_id"])
        session.store.revise(state["item_id"], state["source_key"], expected, new_hash, doc)
        # The database accepted the revision; now adopt it locally.
        for role in evidence_manifest(folder):
            (folder / EVIDENCE_DIR / f"{role}.jpg").replace(folder / "photos" / f"{role}.jpg")
        shutil.rmtree(folder / EVIDENCE_DIR, ignore_errors=True)
        write(folder / "approved.json", doc)
        write(folder / "profile.json", doc["profile"])
        state.update(approved_hash=new_hash, photos=photos, revised_at=now())
        state.pop("analysis_meta_next", None)
        write(folder / "state.json", state)
        draft_path.unlink()
        print(folder.name[:12], "approved a new version; native fields unchanged")
