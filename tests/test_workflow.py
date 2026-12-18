"""Import workflow: approval snapshot, sync state machine, revisions and rebuild (fakes)."""

from contextlib import contextmanager
from uuid import uuid4

import pytest

from wardrobe_intel import workflow
from wardrobe_intel.models import Profile
from wardrobe_intel.staging import read, write
from wardrobe_intel.workflow import (
    approve_one,
    approved,
    attach,
    prepare_revision,
    rebuild,
    resolve_native,
    revise_one,
    sync,
    sync_one,
)


class FakeApi:
    """Same surface as WardrowbeClient / LocalItems as far as the workflow is concerned."""

    def __init__(self):
        self.owner = str(uuid4())
        self.item = str(uuid4())
        self.creates = 0
        self.patches = 0
        self.fail = False
        self.archived = False

    def verify_owner(self):
        pass

    def preflight(self, trust_api=False):
        pass

    def get(self, item_id):
        assert str(item_id) == self.item
        return {
            "id": self.item,
            "user_id": self.owner,
            "status": "ready",
            "is_archived": self.archived,
        }

    def create(self, main, key):
        self.creates += 1
        return self.item

    def item_id_for(self, owner, key):
        return self.item

    def register(self, item_id, key):
        assert str(item_id) == self.item

    def patch(self, item_id, payload):
        self.patches += 1
        if self.fail:
            raise RuntimeError("simulated PATCH failure")


class FakeStore:
    def __init__(self):
        self.saved = {}
        self.documents = {}
        self.revisions = []

    def save(self, item, key, digest, doc):
        if item in self.saved:
            assert self.saved[item] == digest
        self.saved[item] = digest
        self.documents[item] = doc

    def revise(self, item, key, expected, new, doc):
        if self.saved[item] != expected:
            raise ValueError("revision conflict")
        self.saved[item] = new
        self.documents[item] = doc
        self.revisions.append(new)

    def get(self, item):
        return self.documents.get(item)

    def check(self):
        pass


class FakeSession:
    def __init__(self):
        self.config = workflow.DatabaseConfig()  # standalone by default
        self.items = FakeApi()
        self.store = FakeStore()


def use_session(monkeypatch, session):
    @contextmanager
    def open_session(config, trust_api=False, workspace=None):
        yield session

    monkeypatch.setattr(workflow, "open_session", open_session)


def test_verified_label_photo_gate(staged, sample_profile):
    folder, _ = staged()
    document = sample_profile()
    document["analysis"]["care_label_text"] = "do not tumble dry"
    document["review"].update(care_label_verified=True, care_instructions_confirmed="不可滚筒烘干")
    write(folder / "profile.json", document)
    with pytest.raises(ValueError, match="requires staged label/care"):
        approve_one(folder)


def test_approve_freezes_a_snapshot(staged, sample_profile, capsys):
    folder, _ = staged()
    approve_one(folder)
    state = read(folder / "state.json")
    assert state["phase"] == "approved" and len(state["approved_hash"]) == 64
    assert approved(folder, state)["profile"]["analysis"]["name"] == "米白针织衫"
    document = read(folder / "profile.json")
    document["analysis"]["name"] = "changed"
    write(folder / "profile.json", document)
    with pytest.raises(ValueError, match="draft changed"):
        approved(folder, state)
    approve_one(folder)  # re-approving an edited draft replaces the snapshot
    state = read(folder / "state.json")
    assert approved(folder, state)["profile"]["analysis"]["name"] == "changed"


def test_unknown_category_needs_explicit_consent(staged, sample_profile):
    document = sample_profile()
    document["analysis"].update(category="unknown", slot="unknown")
    folder, _ = staged(document)
    with pytest.raises(ValueError, match="unknown category"):
        approve_one(folder)
    approve_one(folder, allow_unknown=True)
    assert read(folder / "state.json")["phase"] == "approved"


def test_sync_dry_run_touches_nothing(staged, capsys):
    folder, _ = staged()
    approve_one(folder)
    assert sync(folder.parents[1], [], apply=False) == 0
    out = capsys.readouterr().out
    assert "PLAN" in out and '"native_patch": {' in out
    assert read(folder / "state.json")["phase"] == "approved"


def test_sync_recovery(staged):
    folder, _ = staged()
    approve_one(folder)
    api, store = FakeApi(), FakeStore()
    api.fail = True
    with pytest.raises(RuntimeError, match="simulated"):
        sync_one(folder, api, store, True)
    assert read(folder / "state.json")["phase"] == "native_patch_pending"
    with pytest.raises(RuntimeError, match="outcome uncertain"):
        sync_one(folder, api, store, True)
    assert api.creates == 1
    api.fail = False
    sync_one(folder, api, store, True, resume_native=True)
    sync_one(folder, api, store, True)
    assert api.creates == 1 and api.patches == 2
    state = read(folder / "state.json")
    assert state["phase"] == "synced" and state["owner_id"] == api.owner
    assert store.saved == {api.item: state["approved_hash"]}


def test_sync_skips_unapproved_and_archived(staged, sample_profile, capsys):
    folder, _ = staged()
    assert sync(folder.parents[1], [], False) == 0
    assert "not approved; skipped" in capsys.readouterr().out
    approve_one(folder)
    api = FakeApi()
    api.archived = True
    with pytest.raises(ValueError, match="archived"):
        sync_one(folder, api, FakeStore(), True)
    assert api.creates == 1 and api.patches == 0


def test_sync_refuses_foreign_owner(staged):
    folder, _ = staged()
    approve_one(folder)
    state = read(folder / "state.json")
    state["owner_id"] = str(uuid4())
    write(folder / "state.json", state)
    with pytest.raises(ValueError, match="another owner"):
        sync_one(folder, FakeApi(), FakeStore(), True)


def test_prepare_revision(staged):
    folder, _ = staged()
    approve_one(folder)
    sync_one(folder, FakeApi(), FakeStore(), True)
    document = read(folder / "profile.json")
    document["analysis"]["aesthetics"]["premium_look"]["value"] = 91
    write(folder / "profile.json", document)
    prepare_revision(folder)
    pending = read(folder / "revision-pending.json")
    assert pending["expected_hash"] != pending["new_hash"]
    assert pending["document"]["profile"]["analysis"]["aesthetics"]["premium_look"]["value"] == 91
    with pytest.raises(ValueError, match="pending revision exists"):
        prepare_revision(folder)


def test_revise_apply_uses_session_and_keeps_native_fields(staged, monkeypatch, capsys):
    folder, _ = staged()
    approve_one(folder)
    api, store = FakeApi(), FakeStore()
    sync_one(folder, api, store, True)
    document = read(folder / "profile.json")
    document["analysis"]["aesthetics"]["premium_look"]["value"] = 91
    write(folder / "profile.json", document)
    prepare_revision(folder)

    session = FakeSession()
    session.items, session.store = api, store
    use_session(monkeypatch, session)

    patches_before = api.patches
    assert revise_one(folder) is None  # preview only
    assert "PLAN revision" in capsys.readouterr().out and store.revisions == []
    revise_one(folder, apply=True)
    state = read(folder / "state.json")
    assert state["approved_hash"] == store.saved[api.item]
    assert store.revisions == [state["approved_hash"]]
    assert not (folder / "revision-pending.json").exists()
    assert api.patches == patches_before  # native fields are never touched by a revision


def test_revise_refuses_when_draft_moved(staged):
    folder, _ = staged()
    approve_one(folder)
    sync_one(folder, FakeApi(), FakeStore(), True)
    document = read(folder / "profile.json")
    document["analysis"]["aesthetics"]["premium_look"]["value"] = 91
    write(folder / "profile.json", document)
    prepare_revision(folder)
    document["analysis"]["name"] = "edited again"
    write(folder / "profile.json", document)
    with pytest.raises(ValueError, match="reconcile"):
        revise_one(folder, apply=False)


def test_resolve_native_after_manual_reconciliation(staged, monkeypatch):
    folder, _ = staged()
    approve_one(folder)
    api, store = FakeApi(), FakeStore()
    api.fail = True
    with pytest.raises(RuntimeError):
        sync_one(folder, api, store, True)
    session = FakeSession()
    session.items, session.store = api, store
    use_session(monkeypatch, session)
    resolve_native(folder)
    state = read(folder / "state.json")
    assert state["phase"] == "synced" and state["native_reconciled_manually"] is True
    assert store.saved == {api.item: state["approved_hash"]}


def test_rebuild_restores_database_from_workspace(staged, monkeypatch, capsys):
    folder, _ = staged()
    approve_one(folder)
    api, store = FakeApi(), FakeStore()
    sync_one(folder, api, store, True)
    store.saved.clear()  # the database lost its content
    session = FakeSession()
    session.items, session.store = api, store
    use_session(monkeypatch, session)
    assert rebuild(folder.parents[1]) == 0
    assert store.saved == {api.item: read(folder / "state.json")["approved_hash"]}
    assert "rebuilt" in capsys.readouterr().out


def test_attach_is_standalone_aware(staged, monkeypatch, tmp_path):
    folder, _ = staged()
    approve_one(folder)
    sync_one(folder, FakeApi(), FakeStore(), True)
    config = workflow.DatabaseConfig()  # default backend: standalone
    with pytest.raises(ValueError, match="standalone"):
        attach(folder.parents[1], [folder.name[:12]], ["back"], False, config)


def test_export_csv_is_formula_safe(staged, sample_profile, tmp_path):
    folder, _ = staged()
    document = sample_profile()
    document["analysis"]["name"] = "=SUM(A1:A2)"
    write(folder / "profile.json", document)
    out = tmp_path / "review.csv"
    workflow.export(folder.parents[1], out)
    rows = out.read_text(encoding="utf-8-sig").splitlines()
    assert rows[0].startswith("source_key,item_id,phase,name,")
    assert "'=SUM(A1:A2)" in rows[1] and "10" in rows[1] and "22" in rows[1]


def test_each_reports_failures_per_item(tmp_path, capsys):
    def boom(folder):
        raise ValueError("nope")

    assert workflow.each(tmp_path, [], boom) == 0 and "No staged items" in capsys.readouterr().out
    (tmp_path / "items").mkdir()
    folder = tmp_path / "items" / ("a" * 64)
    folder.mkdir()
    write(
        folder / "state.json",
        {
            "source_key": "a" * 64,
            "label": "x",
            "photos": {},
            "item_id": None,
            "owner_id": None,
            "approved_hash": None,
            "phase": "staged",
        },
    )
    assert workflow.each(tmp_path, [], boom) == 1
    assert "ERROR: nope" in capsys.readouterr().err


def test_approve_rejects_evidence_from_a_photo_that_was_not_staged(staged, sample_profile):
    """The model may not cite evidence it could not have seen (no label photo was staged)."""
    document = sample_profile()
    document["analysis"]["aesthetics"]["maturity"]["evidence"]["photo_role"] = "label"
    folder, _ = staged(document)
    with pytest.raises(ValueError, match="not staged"):
        approve_one(folder)


class MigratingApi:
    """Attached registry double: only the ids it was told about exist upstream."""

    def __init__(self, existing=()):
        self.owner = str(uuid4())
        self.existing = {str(item) for item in existing}
        self.created = []
        self.patched = []

    def verify_owner(self):
        pass

    def preflight(self, trust_api=False):
        pass

    def get(self, item_id):
        if str(item_id) not in self.existing:
            raise ValueError("item owner/id mismatch")
        return {"id": str(item_id), "user_id": self.owner, "status": "ready"}

    def create(self, main, key):
        new = str(uuid4())
        self.existing.add(new)
        self.created.append((key, new))
        return new

    def patch(self, item_id, payload):
        self.patched.append((str(item_id), payload))
        return self.get(item_id)


class MigratingSession:
    def __init__(self, api):
        self.config = workflow.DatabaseConfig(backend="postgres")
        self.items = api
        self.store = FakeStore()


def standalone_synced(staged):
    """An item as a standalone sync leaves it: its own item id, phase synced."""
    folder, _ = staged()
    approve_one(folder)
    state = read(folder / "state.json")
    state.update(item_id=str(uuid4()), owner_id=str(uuid4()), phase="synced", target="pglite")
    write(folder / "state.json", state)
    return folder, state


def test_migrate_previews_then_rehomes_a_standalone_item(staged, monkeypatch, capsys):
    folder, before = standalone_synced(staged)
    api = MigratingApi()
    session = MigratingSession(api)
    use_session(monkeypatch, session)

    attached = workflow.DatabaseConfig(backend="postgres")
    assert workflow.migrate(folder.parents[1], [], apply=False, config=attached) == 0
    out = capsys.readouterr().out
    assert "PLAN re-home" in out and api.created == []
    assert read(folder / "state.json")["item_id"] == before["item_id"]

    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    after = read(folder / "state.json")
    assert after["item_id"] in api.existing and after["item_id"] != before["item_id"]
    assert after["owner_id"] == api.owner and after["target"] == "postgres"
    assert after["phase"] == "synced"
    assert read(folder / "state.before-migrate.json")["item_id"] == before["item_id"]
    assert (folder / "approved.json").exists()  # the approved snapshot is untouched
    assert session.store.saved == {after["item_id"]: after["approved_hash"]}
    assert len(api.created) == 1 and api.patched

    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    assert "already migrated" in capsys.readouterr().out and len(api.created) == 1


def test_migrate_skips_items_that_already_exist_upstream(staged, monkeypatch, capsys):
    folder, _ = staged()
    approve_one(folder)
    upstream = str(uuid4())
    state = read(folder / "state.json")
    state.update(item_id=upstream, owner_id=str(uuid4()), phase="synced")
    write(folder / "state.json", state)
    api = MigratingApi(existing=[upstream])
    session = MigratingSession(api)
    session.store.save(
        upstream, state["source_key"], state["approved_hash"], read(folder / "approved.json")
    )
    use_session(monkeypatch, session)

    attached = workflow.DatabaseConfig(backend="postgres")
    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    assert "already migrated" in capsys.readouterr().out
    assert api.created == []
    assert read(folder / "state.json")["target"] == "postgres"


def test_migrate_requires_the_attached_backend(staged):
    folder, _ = staged()
    approve_one(folder)
    with pytest.raises(ValueError, match="DB_BACKEND=postgres"):
        workflow.migrate(folder.parents[1], [], apply=False)


def test_migrate_skips_unapproved_items(staged, monkeypatch, capsys):
    folder, _ = staged()
    use_session(monkeypatch, MigratingSession(MigratingApi()))
    attached = workflow.DatabaseConfig(backend="postgres")
    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    assert "not approved" in capsys.readouterr().out


def test_migrate_preview_never_writes_state(staged, monkeypatch, capsys):
    folder, before = standalone_synced(staged)
    api = MigratingApi(existing=[before["item_id"]])
    use_session(monkeypatch, MigratingSession(api))

    # Upstream item exists, profile missing: a preview must stay read-only.
    assert (
        workflow.migrate(
            folder.parents[1], [], apply=False, config=workflow.DatabaseConfig(backend="postgres")
        )
        == 0
    )
    assert "PLAN finish" in capsys.readouterr().out
    assert read(folder / "state.json") == before

    # Upstream item and profile both present: still read-only.
    session = MigratingSession(api)
    session.store.save(
        before["item_id"],
        before["source_key"],
        before["approved_hash"],
        read(folder / "approved.json"),
    )
    use_session(monkeypatch, session)
    assert (
        workflow.migrate(
            folder.parents[1], [], apply=False, config=workflow.DatabaseConfig(backend="postgres")
        )
        == 0
    )
    assert "PLAN already migrated" in capsys.readouterr().out
    assert read(folder / "state.json") == before


def test_migrate_resumes_when_upload_succeeded_but_profile_is_missing(staged, monkeypatch, capsys):
    folder, before = standalone_synced(staged)
    api = MigratingApi(existing=[before["item_id"]])  # the upload had already succeeded
    session = MigratingSession(api)
    use_session(monkeypatch, session)

    attached = workflow.DatabaseConfig(backend="postgres")
    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    assert "synced" in capsys.readouterr().out
    after = read(folder / "state.json")
    assert after["item_id"] == before["item_id"]  # the existing upstream item is kept
    assert after["owner_id"] == api.owner and after["target"] == "postgres"
    assert session.store.documents[before["item_id"]] == read(folder / "approved.json")
    assert api.created == []  # no second upload

    assert workflow.migrate(folder.parents[1], [], apply=True, config=attached) == 0
    assert "already migrated" in capsys.readouterr().out


def test_migrate_refuses_a_diverged_profile(staged, monkeypatch, capsys):
    folder, before = standalone_synced(staged)
    api = MigratingApi(existing=[before["item_id"]])
    session = MigratingSession(api)
    diverged = read(folder / "approved.json")
    diverged["derived"]["temperature"]["min_c"] = -5
    session.store.documents[before["item_id"]] = diverged
    session.store.saved[before["item_id"]] = "0" * 64
    use_session(monkeypatch, session)

    # `each` turns the conflict into exit code 1 and one message per item.
    code = workflow.migrate(
        folder.parents[1], [], apply=True, config=workflow.DatabaseConfig(backend="postgres")
    )
    assert code == 1
    assert "differs from this approved snapshot" in capsys.readouterr().err


def test_rebuild_refuses_an_item_from_another_backend(staged, monkeypatch, capsys):
    folder, _ = staged()
    approve_one(folder)
    state = read(folder / "state.json")
    state.update(item_id=str(uuid4()), owner_id=str(uuid4()), phase="synced", target="postgres")
    write(folder / "state.json", state)
    use_session(monkeypatch, FakeSession())

    assert workflow.rebuild(folder.parents[1]) == 1
    assert "synced to postgres" in capsys.readouterr().err


def test_rebuild_refuses_foreign_item_ids(staged, monkeypatch, capsys):
    folder, _ = staged()
    approve_one(folder)
    state = read(folder / "state.json")
    state.update(item_id=str(uuid4()), owner_id=str(uuid4()), phase="synced")  # no target
    write(folder / "state.json", state)
    use_session(monkeypatch, FakeSession())

    assert workflow.rebuild(folder.parents[1]) == 1
    assert "was not created by this workspace" in capsys.readouterr().err


def test_add_evidence_and_approve_a_new_version(
    staged, photo, sample_profile, monkeypatch, tmp_path
):
    folder, _ = staged()
    approve_one(folder)
    api, store = FakeApi(), FakeStore()
    sync_one(folder, api, store, True)
    before_hash = read(folder / "state.json")["approved_hash"]

    label = photo(tmp_path / "label.png")
    record = workflow.add_evidence(folder, "label", label)
    assert record["jpeg_sha256"] and (folder / "evidence" / "label.jpg").is_file()
    with pytest.raises(ValueError, match="already staged"):
        workflow.add_evidence(folder, "label", label)
    with pytest.raises(ValueError, match="role must be"):
        workflow.add_evidence(folder, "main", label)

    next_draft = sample_profile()
    next_draft["analysis"]["name"] = "米白针织衫 v2"
    write(folder / "profile.next.json", next_draft)

    session = FakeSession()
    session.items, session.store = api, store
    use_session(monkeypatch, session)

    workflow.approve_next(folder, apply=False)  # plan only
    assert read(folder / "state.json")["approved_hash"] == before_hash

    workflow.approve_next(folder, apply=True)
    state = read(folder / "state.json")
    assert state["approved_hash"] != before_hash and "label" in state["photos"]
    assert read(folder / "profile.json")["analysis"]["name"] == "米白针织衫 v2"
    assert store.revisions == [state["approved_hash"]]
    assert not (folder / "profile.next.json").exists()
    assert not (folder / "evidence").exists()
    assert (folder / "photos" / "label.jpg").is_file()
    assert approved(folder, state)["photos"] == state["photos"]


def test_reanalyze_writes_a_pending_next_draft(
    staged, photo, sample_profile, monkeypatch, tmp_path
):
    class FakeVision:
        model = "fake-vl"

        def __init__(self):
            self.last_usage = {"total_tokens": 42}

        def analyze(self, photos):
            assert "label" in photos  # the evidence photo was fed to the model
            return Profile.model_validate(sample_profile()).analysis, "{}"

        def close(self):
            pass

    folder, _ = staged()
    approve_one(folder)
    workflow.add_evidence(folder, "label", photo(tmp_path / "label.png"))
    monkeypatch.setattr(
        workflow, "VisionClient", type("V", (), {"from_env": staticmethod(FakeVision)})
    )

    assert workflow.reanalyze(folder.parents[1], folder.name[:12]) == 0
    next_draft = read(folder / "profile.next.json")
    assert next_draft["analysis"]["category"] == "sweater"
    assert read(folder / "state.json")["analysis_meta_next"]["usage"] == {"total_tokens": 42}
    # the approved snapshot is untouched until someone approves the next draft
    assert read(folder / "approved.json")["profile"]["analysis"]["name"] == "米白针织衫"


def test_reanalyze_requires_an_approved_item(staged):
    folder, _ = staged()
    with pytest.raises(ValueError, match="approve the item first"):
        workflow.reanalyze(folder.parents[1], folder.name[:12])
