"""Local web app: authentication, paths, sync, state guards, capture and CSRF."""

import io
import re
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from wardrobe_intel.jobs import JobQueue, JobWorker
from wardrobe_intel.staging import read, stage_one, write
from wardrobe_intel.storage import DatabaseConfig, PgliteConfig, PgliteHost
from wardrobe_intel.web import create_app

pytestmark = pytest.mark.pglite

FORM = {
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


def start_app(workspace, config, *, csrf=False, token="test-token"):
    host = PgliteHost(PgliteConfig(data_dir=config.pglite_data_dir)).start()
    attached = replace(config, pglite_port=host.port)
    queue = JobQueue(workspace)
    worker = JobWorker(queue, workspace, analyze=lambda kind, key: None)
    app, _space = create_app(
        workspace,
        attached,
        token=token,
        secret_key="test-secret",
        queue=queue,
        worker=worker,
        start_worker=False,
        csrf_enabled=csrf,
    )
    return app, host, queue


def login(client):
    return client.post("/login", data={"token": "test-token"})


def staged_folder(tmp_path, photo, sample_profile):
    workspace = tmp_path / "wardrobe"
    key, _ = stage_one(workspace, "x", {"main": photo(tmp_path / "m.png")})
    folder = workspace / "items" / key
    write(folder / "profile.json", sample_profile())
    return workspace, folder, key


def test_authentication_media_and_export(synced_workspace):
    workspace, folder, config = synced_workspace
    app, host, _queue = start_app(workspace, config)
    try:
        client = app.test_client()
        response = client.get("/")
        assert response.status_code == 302 and "/login" in response.headers["Location"]
        assert client.get("/healthz").status_code == 200
        assert client.post("/login", data={"token": "wrong"}).status_code == 200
        assert login(client).status_code == 302

        assert client.get("/").status_code == 200
        media = client.get(f"/media/{folder.name}/main.jpg")
        assert media.status_code == 200 and media.mimetype == "image/jpeg"
        assert client.get(f"/media/{folder.name}/state.json").status_code == 404
        assert client.get(f"/media/{folder.name}/%2E%2E/state.json").status_code == 404
        assert client.get("/review").status_code == 200
        assert client.get("/jobs").status_code == 200

        export = client.get("/export")
        assert export.status_code == 200 and export.mimetype == "application/zip"
        names = zipfile.ZipFile(io.BytesIO(export.data)).namelist()
        assert "manifest.json" in names and "db/profiles.jsonl" in names
        assert any(name.endswith("photos/main.jpg") for name in names)
        assert "jobs.sqlite3" in names

        client.post("/logout")
        assert client.get("/").status_code == 302
    finally:
        host.stop()


def test_relative_workspace_still_serves_media(tmp_path, monkeypatch, photo, sample_profile):
    workspace = tmp_path / "wardrobe"
    key, _ = stage_one(workspace, "x", {"main": photo(tmp_path / "m.png")})
    write(workspace / "items" / key / "profile.json", sample_profile())
    monkeypatch.chdir(tmp_path)
    app, host, _queue = start_app(Path("wardrobe"), DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        response = client.get(f"/media/{key}/main.jpg")
        assert response.status_code == 200  # the regression: a relative workspace used to 404
    finally:
        host.stop()


def test_five_step_axes_and_continuous_styles(tmp_path, photo, sample_profile):
    workspace, folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        form = {**FORM, "styles": "old_money:92"}  # the model's scale is 0-100, not 5 steps
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
        document = read(folder / "profile.json")
        assert document["analysis"]["styles"][0]["affinity"] == 92
        assert document["analysis"]["aesthetics"]["maturity"]["value"] == 75

        bad = {**form, "maturity": "66"}  # off-grid is refused for the axes
        client.post(f"/review/{key}/save", data=bad)
        assert read(folder / "profile.json")["analysis"]["aesthetics"]["maturity"]["value"] == 75
    finally:
        host.stop()


def test_saving_preserves_untouched_hex_and_evidence(tmp_path, photo, sample_profile):
    workspace, folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        page = client.get(f"/review/{key}").get_data(as_text=True)
        assert "保留模型原值 63" in page  # off-grid model values are kept explicitly
        original = read(folder / "profile.json")
        axes = ("maturity", "visual_hardness", "premium_look", "formality", "physical_stiffness")
        # Submit as the browser would: the five-step slider plus the "keep" switch
        # for the model's continuous value.
        form = {
            "mode": "draft",
            "name": original["analysis"]["name"],
            "category": original["analysis"]["category"],
            "slot": original["analysis"]["slot"],
            "colors": original["analysis"]["colors"][0]["name"],
            "thickness": original["analysis"]["thickness"],
            "styles": "old_money:92",
            **{axis: str(original["analysis"]["aesthetics"][axis]["value"]) for axis in axes},
            **{f"{axis}_keep": "on" for axis in axes},
        }
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
        saved = read(folder / "profile.json")
        assert saved["analysis"]["colors"][0]["hex"] == original["analysis"]["colors"][0]["hex"]
        assert saved["analysis"]["aesthetics"]["maturity"]["value"] == 63
        maturity = saved["analysis"]["aesthetics"]["maturity"]
        assert maturity["evidence"]["source"] == "visual"
        assert maturity["evidence"]["confidence"] == pytest.approx(0.85)

        changed = {**form, "maturity": "25"}
        changed.pop("maturity_keep")  # the reviewer moved this slider
        assert client.post(f"/review/{key}/save", data=changed).status_code == 302
        updated = read(folder / "profile.json")["analysis"]["aesthetics"]["maturity"]
        assert updated["value"] == 25 and updated["evidence"]["source"] == "user"
    finally:
        host.stop()


def test_approved_items_cannot_be_edited_from_the_draft_page(
    tmp_path, photo, sample_profile, monkeypatch
):
    from wardrobe_intel import workflow
    from wardrobe_intel.session import open_session
    from wardrobe_intel.storage import DatabaseConfig

    workspace, folder, key = staged_folder(tmp_path, photo, sample_profile)
    workflow.approve_one(folder)
    config = DatabaseConfig.for_workspace(workspace)
    with open_session(config, workspace=workspace) as session:
        workflow.sync_one(folder, session.items, session.store, True, target=config.backend)

    app, host, _queue = start_app(workspace, config)
    try:
        client = app.test_client()
        login(client)
        page = client.get(f"/review/{key}")
        assert page.status_code == 200
        assert "不能再从草稿页修改" in page.get_data(as_text=True)

        before = read(folder / "profile.json")
        response = client.post(f"/review/{key}/save", data={**FORM, "name": "被改掉了"})
        assert response.status_code == 302
        assert read(folder / "profile.json") == before  # nothing was written
    finally:
        host.stop()


def test_approve_then_sync_reaches_the_wardrobe(tmp_path, photo, sample_profile):
    workspace, folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        assert client.post(f"/review/{key}/approve", data=FORM).status_code == 302
        assert read(folder / "state.json")["phase"] == "approved"

        response = client.post(f"/review/{key}/sync")
        assert response.status_code == 302
        state = read(folder / "state.json")
        assert state["phase"] == "synced" and state["item_id"]
        page = client.get("/")
        assert page.status_code == 200
        assert FORM["name"] in page.get_data(as_text=True)
    finally:
        host.stop()


def test_batch_sync_from_the_review_page(tmp_path, photo, sample_profile):
    workspace = tmp_path / "wardrobe"
    folders = []
    for index in range(2):
        key, _ = stage_one(workspace, f"x{index}", {"main": photo(tmp_path / f"{index}.png")})
        folder = workspace / "items" / key
        document = sample_profile()
        document["analysis"]["name"] = f"合成 {index}"
        write(folder / "profile.json", document)
        folders.append((folder, key))
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        for _folder, key in folders:
            assert client.post(f"/review/{key}/approve", data=FORM).status_code == 302
        assert client.post("/sync").status_code == 302
        assert all(read(folder / "state.json")["phase"] == "synced" for folder, _ in folders)
    finally:
        host.stop()


def test_next_page_without_a_draft_is_not_a_404(synced_workspace):
    workspace, folder, config = synced_workspace
    app, host, _queue = start_app(workspace, config)
    try:
        client = app.test_client()
        login(client)
        response = client.get(f"/review/{folder.name}?mode=next")
        assert response.status_code == 200
        assert "补拍" in response.get_data(as_text=True)
        assert client.get(f"/media/{folder.name}/main.jpg").status_code == 200
    finally:
        host.stop()


def test_capture_partial_failure_still_queues_the_successes(tmp_path):
    workspace = tmp_path / "wardrobe"
    config = DatabaseConfig.for_workspace(workspace)
    app, host, queue = start_app(workspace, config)
    try:
        client = app.test_client()
        login(client)
        good = io.BytesIO()
        Image.new("RGB", (32, 40), "white").save(good, format="PNG")
        good.seek(0)
        response = client.post(
            "/capture",
            data={
                "mode": "batch",
                "photos": [
                    (good, "good.png"),
                    (io.BytesIO(b"definitely not an image"), "broken.png"),
                ],
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 302
        folders = list((workspace / "items").iterdir())
        assert len(folders) == 1
        jobs = queue.list()
        assert len(jobs) == 1 and jobs[0]["kind"] == "analyze" and jobs[0]["status"] == "pending"
    finally:
        host.stop()


def test_csrf_is_required_for_writes(tmp_path, photo, sample_profile):
    workspace, _folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace), csrf=True)
    try:
        client = app.test_client()
        login(client)
        assert client.post(f"/review/{key}/save", data=FORM).status_code == 400

        page = client.get(f"/review/{key}")
        token = re.search(r'name="csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        form = {**FORM, "csrf": token}
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
    finally:
        host.stop()


def test_upload_size_limit(tmp_path, photo, sample_profile):
    workspace, _folder, _key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        app.config["MAX_CONTENT_LENGTH"] = 1024
        client = app.test_client()
        login(client)
        response = client.post(
            "/capture",
            data={"mode": "batch", "photos": [(io.BytesIO(b"x" * 4096), "big.png")]},
            content_type="multipart/form-data",
        )
        assert response.status_code == 413
    finally:
        host.stop()


def test_single_user_password_login(tmp_path, photo, sample_profile):
    from wardrobe_intel.web import auth as web_auth

    workspace, _folder, _key = staged_folder(tmp_path, photo, sample_profile)
    web_auth.set_user(workspace, "msh", "correct horse battery")
    stored = (workspace / "web-auth.json").read_text(encoding="utf-8")
    assert "correct horse battery" not in stored and '"username": "msh"' in stored
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        page = client.get("/login").get_data(as_text=True)
        assert "用户名" in page and "密码" in page

        bad = client.post("/login", data={"username": "msh", "password": "wrong password"})
        assert bad.status_code == 200 and "用户名或密码不正确" in bad.get_data(as_text=True)
        wrong_user = client.post(
            "/login", data={"username": "other", "password": "correct horse battery"}
        )
        assert wrong_user.status_code == 200
        assert client.get("/").status_code == 302  # still anonymous

        ok = client.post("/login", data={"username": "msh", "password": "correct horse battery"})
        assert ok.status_code == 302
        assert client.get("/").status_code == 200
        assert client.get("/login").status_code == 302  # signed in: back to the wardrobe

        # The access token stays a fallback for scripts and private networks.
        client.post("/logout")
        assert client.post("/login", data={"token": "test-token"}).status_code == 302
        assert client.get("/").status_code == 200
    finally:
        host.stop()


def test_path_prefix_behind_a_reverse_proxy(tmp_path, photo, sample_profile):
    workspace, _folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    headers = {"X-Forwarded-Prefix": "/wardrobe", "X-Forwarded-Proto": "https"}
    try:
        client = app.test_client()
        response = client.get("/", headers=headers)
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/wardrobe/login")
        assert "next=/wardrobe/" in response.headers["Location"]

        html = client.get("/login", headers=headers).get_data(as_text=True)
        assert 'href="/wardrobe/static/style.css"' in html

        logged_in = client.post("/login", data={"token": "test-token"}, headers=headers)
        assert logged_in.status_code == 302 and logged_in.headers["Location"] == "/wardrobe/"
        page = client.get("/", headers=headers).get_data(as_text=True)
        assert 'href="/wardrobe/review"' in page
        review = client.get(f"/review/{key}", headers=headers)
        assert review.status_code == 200
        assert f"/wardrobe/media/{key}/main.jpg" in review.get_data(as_text=True)

        # A next target outside the prefix is ignored rather than followed.
        client.post("/logout", headers=headers)
        other = client.post("/login?next=/elsewhere", data={"token": "test-token"}, headers=headers)
        assert other.headers["Location"] == "/wardrobe/"
        client.post("/logout", headers=headers)
        prefixed = client.post(
            "/login?next=%2Fwardrobe%2Freview", data={"token": "test-token"}, headers=headers
        )
        assert prefixed.headers["Location"] == "/wardrobe/review"
    finally:
        host.stop()


def test_review_page_without_a_draft_explains_and_requeues(tmp_path, photo):
    workspace = tmp_path / "wardrobe"
    key, _ = stage_one(workspace, "x", {"main": photo(tmp_path / "m.png")})
    app, host, queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        page = client.get(f"/review/{key}")
        assert page.status_code == 200
        assert "还没有可审核的草稿" in page.get_data(as_text=True)

        assert client.post(f"/review/{key}/analyze").status_code == 302
        jobs = queue.for_item(key)
        assert len(jobs) == 1 and jobs[0]["kind"] == "analyze"
        assert jobs[0]["status"] == "pending"
        again = client.get(f"/review/{key}").get_data(as_text=True)
        assert "分析排队中" in again  # the queue state is shown in Chinese
    finally:
        host.stop()


def test_unknown_wins_over_keep_model_value(tmp_path, photo, sample_profile):
    workspace, folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, _queue = start_app(workspace, DatabaseConfig.for_workspace(workspace))
    try:
        client = app.test_client()
        login(client)
        original = read(folder / "profile.json")["analysis"]
        axes = ("maturity", "visual_hardness", "premium_look", "formality", "physical_stiffness")
        form = {
            "mode": "draft",
            "name": original["name"],
            "category": original["category"],
            "slot": original["slot"],
            "colors": original["colors"][0]["name"],
            "thickness": original["thickness"],
            "styles": "old_money:92",
            **dict.fromkeys(axes, "50"),
            **{f"{axis}_keep": "on" for axis in axes},
            "maturity_unknown": "on",  # the reviewer ticked both: unknown must win
        }
        assert client.post(f"/review/{key}/save", data=form).status_code == 302
        saved = read(folder / "profile.json")["analysis"]["aesthetics"]
        assert saved["maturity"]["value"] is None
        assert saved["maturity"]["evidence"]["confidence"] == 0
        assert saved["visual_hardness"] == original["aesthetics"]["visual_hardness"]
    finally:
        host.stop()


def test_retry_button_carries_a_csrf_token(tmp_path, photo, sample_profile):
    workspace, _folder, key = staged_folder(tmp_path, photo, sample_profile)
    app, host, queue = start_app(workspace, DatabaseConfig.for_workspace(workspace), csrf=True)
    try:
        client = app.test_client()
        login(client)
        job_id = queue.enqueue("analyze", key)
        for _ in range(3):  # exhaust the attempts so the job ends as failed
            job = queue.claim()
            queue.finish(job["id"], "model offline")
        page = client.get("/jobs").get_data(as_text=True)
        assert f'action="/jobs/{job_id}/retry"' in page
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        assert client.post(f"/jobs/{job_id}/retry", data={"csrf": token}).status_code == 302
        assert queue.get(job_id)["status"] == "pending"
    finally:
        host.stop()
