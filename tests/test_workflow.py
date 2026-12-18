"""Import workflow: approval snapshot, sync state machine, revisions and rebuild (fakes)."""

from contextlib import contextmanager
from uuid import uuid4

import pytest

from wardrobe_intel import workflow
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

    def register(self, item_id, key):
        assert str(item_id) == self.item

    def patch(self, item_id, payload):
        self.patches += 1
        if self.fail:
            raise RuntimeError("simulated PATCH failure")


class FakeStore:
    def __init__(self):
        self.saved = {}
        self.revisions = []

    def save(self, item, key, digest, doc):
        if item in self.saved:
            assert self.saved[item] == digest
        self.saved[item] = digest

    def revise(self, item, key, expected, new, doc):
        if self.saved[item] != expected:
            raise ValueError("revision conflict")
        self.saved[item] = new
        self.revisions.append(new)

    def check(self):
        pass


class FakeSession:
    def __init__(self):
        self.config = workflow.DatabaseConfig()  # standalone by default
        self.items = FakeApi()
        self.store = FakeStore()


def use_session(monkeypatch, session):
    @contextmanager
    def open_session(config, trust_api=False):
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
    document["analysis"]["category"] = "unknown"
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
