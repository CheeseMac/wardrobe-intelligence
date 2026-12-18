"""Local web app: authentication, media guards, review forms and export."""

import io
import zipfile
from dataclasses import replace

import pytest
from PIL import Image

from wardrobe_intel.jobs import JobQueue, JobWorker
from wardrobe_intel.staging import read, stage_one, write
from wardrobe_intel.storage import DatabaseConfig, PgliteConfig, PgliteHost
from wardrobe_intel.web import create_app

pytestmark = pytest.mark.pglite


def start_app(workspace, config):
    host = PgliteHost(PgliteConfig(data_dir=config.pglite_data_dir)).start()
    attached = replace(config, pglite_port=host.port)
    queue = JobQueue(workspace)
    worker = JobWorker(queue, workspace, analyze=lambda kind, key: None)
    app, _space = create_app(
        workspace,
        attached,
        token="test-token",
        secret_key="test-secret",
        queue=queue,
        worker=worker,
        start_worker=False,
    )
    return app, host


def login(client):
    return client.post("/login", data={"token": "test-token"})


def test_authentication_and_media_guards(synced_workspace):
    workspace, folder, config = synced_workspace
    app, host = start_app(workspace, config)
    try:
        client = app.test_client()
        response = client.get("/")
        assert response.status_code == 302 and "/login" in response.headers["Location"]
        assert client.get("/healthz").status_code == 200  # no session needed for a liveness probe
        assert client.post("/login", data={"token": "wrong"}).status_code == 200
        assert login(client).status_code == 302

        assert client.get("/").status_code == 200
        media = client.get(f"/media/{folder.name}/main.jpg")
        assert media.status_code == 200 and media.mimetype == "image/jpeg"
        # Only the five known photo names are served; nothing else in the item folder.
        assert client.get(f"/media/{folder.name}/state.json").status_code == 404
        assert client.get(f"/media/{folder.name}/%2E%2E/state.json").status_code == 404
        assert client.get("/review").status_code == 200
        assert client.get("/jobs").status_code == 200

        export = client.get("/export")
        assert export.status_code == 200 and export.mimetype == "application/zip"
        names = zipfile.ZipFile(io.BytesIO(export.data)).namelist()
        assert "manifest.json" in names
        assert "db/profiles.jsonl" in names
        assert any(name.endswith("photos/main.jpg") for name in names)

        client.post("/logout")
        assert client.get("/").status_code == 302
    finally:
        host.stop()


def test_review_form_uses_five_steps_and_approves(tmp_path, photo, sample_profile):
    workspace = tmp_path / "wardrobe"
    key, _ = stage_one(workspace, "x", {"main": photo(tmp_path / "m.png")})
    folder = workspace / "items" / key
    write(folder / "profile.json", sample_profile())
    config = DatabaseConfig.for_workspace(workspace)
    app, host = start_app(workspace, config)
    try:
        client = app.test_client()
        login(client)
        page = client.get(f"/review/{key}")
        assert page.status_code == 200
        assert 'step="25"' in page.get_data(as_text=True)

        form = {
            "mode": "draft",
            "name": "米白针织衫（复核）",
            "category": "sweater",
            "slot": "midlayer",
            "colors": "beige",
            "thickness": "medium",
            "styles": "old_money:75",
            "maturity": "75",
            "visual_hardness": "25",
            "premium_look": "75",
            "formality": "50",
            "physical_stiffness": "25",
        }
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
        document = read(folder / "profile.json")
        assert document["analysis"]["aesthetics"]["maturity"]["value"] == 75
        assert document["analysis"]["aesthetics"]["physical_stiffness"]["value"] == 25
        assert document["analysis"]["styles"][0]["tag"] == "old_money"

        # 5-step validation: an off-grid value is refused and the draft is not overwritten.
        bad = {**form, "maturity": "66"}
        client.post(f"/review/{key}/save", data=bad)
        assert read(folder / "profile.json")["analysis"]["aesthetics"]["maturity"]["value"] == 75

        response = client.post(f"/review/{key}/approve", data=form)
        assert response.status_code == 302
        assert read(folder / "state.json")["phase"] == "approved"
    finally:
        host.stop()


def test_unknown_axis_and_evidence_upload(tmp_path, photo, sample_profile):
    workspace = tmp_path / "wardrobe"
    key, _ = stage_one(workspace, "x", {"main": photo(tmp_path / "m.png")})
    folder = workspace / "items" / key
    write(folder / "profile.json", sample_profile())
    config = DatabaseConfig.for_workspace(workspace)
    app, host = start_app(workspace, config)
    try:
        client = app.test_client()
        login(client)
        form = {
            "mode": "draft",
            "name": "未知成熟度",
            "category": "sweater",
            "slot": "midlayer",
            "colors": "beige",
            "thickness": "medium",
            "styles": "",
            "maturity": "50",
            "maturity_unknown": "on",
            "visual_hardness": "25",
            "premium_look": "75",
            "formality": "50",
            "physical_stiffness": "25",
        }
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
        document = read(folder / "profile.json")
        assert document["analysis"]["aesthetics"]["maturity"]["value"] is None
        assert document["analysis"]["aesthetics"]["maturity"]["evidence"]["confidence"] == 0

        label = tmp_path / "label.jpg"
        Image.new("RGB", (40, 40), "white").save(label)
        with label.open("rb") as handle:
            response = client.post(
                f"/review/{key}/evidence",
                data={"role": "label", "photo": (handle, "label.jpg")},
                content_type="multipart/form-data",
            )
        assert response.status_code == 302
        assert (folder / "evidence" / "label.jpg").is_file()
    finally:
        host.stop()
