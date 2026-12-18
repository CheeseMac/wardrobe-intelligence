"""Local web application: mobile capture, review, wardrobe browser and jobs.

One process serves one workspace over loopback by default. Access requires the
token stored in ``<workspace>/web-token`` (printed by the serve command); the
session cookie is signed with ``<workspace>/web-secret``. There is deliberately
no SQL endpoint, no public database port and no media route without a session:
the embedded database is a single-user development database, not a server.
"""

from __future__ import annotations

import atexit
import contextlib
import hmac
import io
import json
import re
import secrets
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import NotFound

from wardrobe_intel import backup, workflow
from wardrobe_intel.jobs import JobQueue, JobWorker
from wardrobe_intel.models import CATEGORY_SLOTS, Profile
from wardrobe_intel.session import open_session
from wardrobe_intel.staging import discover_entry, read, records, stage_one, write
from wardrobe_intel.storage import DatabaseConfig, PgliteConfig, PgliteHost, served_port

AXES = ("maturity", "visual_hardness", "premium_look", "formality", "physical_stiffness")
AXIS_LABELS = {
    "maturity": ("年轻 / 童趣", "成熟 / 稳重"),
    "visual_hardness": ("柔和", "硬朗"),
    "premium_look": ("基础随意", "精致贵气"),
    "formality": ("居家运动", "正式礼服"),
    "physical_stiffness": ("柔软垂坠", "挺括刚硬"),
}
STEPS = (0, 25, 50, 75, 100)
ROLES = ("main", "back", "detail", "label", "care")
SLOTS = ("top", "midlayer", "outerwear", "bottom", "onepiece", "shoes", "accessory", "unknown")
THICKNESSES = ("very_light", "light", "medium", "heavy", "very_heavy", "unknown")
MEDIA_NAME = re.compile(r"^(main|back|detail|label|care)\.jpg$")


def _load_or_create_secret(path: Path, maker) -> str:
    path = Path(path)
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    value = maker()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return value


def _hex(value: str | None) -> bool:
    return bool(value) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _styles_text(analysis) -> str:
    return ", ".join(f"{tag.tag}:{tag.affinity}" for tag in analysis.styles)


def _styles_text_raw(analysis: dict) -> str:
    """Style text for a draft that no longer validates (legacy or hand-edited)."""
    tags = analysis.get("styles", [])
    return ", ".join(f"{tag.get('tag')}:{tag.get('affinity')}" for tag in tags)


def _parse_styles(text: str) -> list[dict]:
    tags = []
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        name, _, affinity = part.partition(":")
        name = name.strip()
        try:
            value = int(affinity) if affinity.strip() else 75
        except ValueError as exc:
            raise ValueError(f"风格亲和度不是数字：{part}") from exc
        if value not in STEPS:
            raise ValueError(f"风格亲和度只能是 0/25/50/75/100：{part}")
        tags.append({"tag": name, "affinity": value})
    return tags


def _axis_value(form, axis: str):
    if form.get(f"{axis}_unknown"):
        return None, {
            "source": "user",
            "confidence": 0,
            "detail": "reviewed in the web UI: not established",
            "photo_role": None,
        }
    raw = form.get(axis, "")
    if raw == "":
        raise ValueError(f"请为 {axis} 选择一档，或勾选“不确定”")
    value = int(raw)
    if value not in STEPS:
        raise ValueError(f"{axis} 只能是 0/25/50/75/100")
    return value, {
        "source": "user",
        "confidence": 1.0,
        "detail": "reviewed in the web UI",
        "photo_role": "main",
    }


def apply_form(document: dict, form) -> dict:
    """Merge the review form into a profile document; validation stays in Pydantic."""
    analysis = document["analysis"]
    analysis["name"] = (form.get("name") or "").strip()
    analysis["category"] = form.get("category") or "unknown"
    analysis["slot"] = form.get("slot") or "unknown"
    colors = (form.get("colors") or "").replace("，", ",").split(",")
    analysis["colors"] = [
        {"name": part.strip().lower(), "hex": None} for part in colors if part.strip()
    ][:5]
    analysis["pattern"] = (form.get("pattern") or "").strip() or None
    analysis["fit"] = (form.get("fit") or "").strip() or None
    analysis["thickness"] = form.get("thickness") or "unknown"
    for axis in AXES:
        value, evidence = _axis_value(form, axis)
        analysis["aesthetics"][axis] = {"value": value, "evidence": evidence}
    analysis["styles"] = [
        {
            "tag": tag["tag"],
            "affinity": tag["affinity"],
            "evidence": {
                "source": "user",
                "confidence": 1.0,
                "detail": "reviewed in the web UI",
                "photo_role": "main",
            },
        }
        for tag in _parse_styles(form.get("styles", ""))
    ]
    review = document.get("review", {})
    review["composition_verified"] = bool(form.get("composition_verified"))
    review["care_label_verified"] = bool(form.get("care_label_verified"))
    review["brand_size_verified"] = bool(form.get("brand_size_verified"))
    review["care_instructions_confirmed"] = (
        form.get("care_instructions_confirmed") or ""
    ).strip() or None
    review["notes"] = (form.get("notes") or "").strip() or None
    document["review"] = review
    return Profile.model_validate(document).model_dump(mode="json")


class Workspace:
    """Filesystem helpers for one workspace, shared by the routes."""

    def __init__(self, path: Path, config: DatabaseConfig) -> None:
        self.path = Path(path).resolve()
        self.config = config

    def folders(self) -> list[Path]:
        return records(self.path)

    def folder(self, item_key: str) -> Path:
        folders = records(self.path, [item_key])
        if not folders:
            abort(404)
        return folders[0]

    def state(self, folder: Path) -> dict:
        return read(folder / "state.json")

    def by_item_id(self) -> dict[str, Path]:
        mapping = {}
        for folder in self.folders():
            state = self.state(folder)
            if state.get("item_id"):
                mapping[str(state["item_id"])] = folder
        return mapping


def create_app(
    workspace_path: Path,
    config: DatabaseConfig | None = None,
    *,
    token: str | None = None,
    secret_key: str | None = None,
    queue: JobQueue | None = None,
    worker: JobWorker | None = None,
    start_worker: bool = True,
):
    """Build the Flask app for one workspace. Returns ``(app, workspace)``."""
    workspace_path = Path(workspace_path)
    workspace_path.mkdir(parents=True, exist_ok=True)
    config = config or DatabaseConfig.for_workspace(workspace_path)
    db_host = None
    if start_worker and config.standalone and served_port(config) is None:
        # One host for the lifetime of the app: page loads stay fast, and other
        # commands can attach with PGLITE_PORT instead of fighting for the
        # data directory. `db serve` keeps working when started first.
        db_host = PgliteHost(PgliteConfig(data_dir=config.pglite_data_dir, port=config.pglite_port))
        db_host.start()
        atexit.register(db_host.stop)
        config = replace(config, pglite_port=db_host.port)
    space = Workspace(workspace_path, config)
    app = Flask(__name__)
    app.secret_key = secret_key or _load_or_create_secret(
        workspace_path / "web-secret", lambda: secrets.token_urlsafe(32)
    )
    app.config["TOKEN"] = token or _load_or_create_secret(
        workspace_path / "web-token", lambda: secrets.token_urlsafe(24)
    )
    app.config["WORKSPACE"] = space
    app.config["DB_HOST"] = db_host
    app.config["QUEUE"] = queue or JobQueue(workspace_path)
    app.config["WORKER"] = worker or JobWorker(app.config["QUEUE"], workspace_path)
    if start_worker:
        app.config["WORKER"].start()

    def ctx(**extra):
        return {
            "jobs": app.config["QUEUE"].counts(),
            "backend": config.backend,
            **extra,
        }

    @app.before_request
    def guard():
        if request.endpoint in {"login", "static", "healthz"}:
            return None
        if not session.get("authenticated"):
            return redirect(url_for("login", next=request.path))
        return None

    # -- authentication ------------------------------------------------------
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            given = request.form.get("token", "")
            if hmac.compare_digest(given, app.config["TOKEN"]):
                session["authenticated"] = True
                return redirect(request.args.get("next") or url_for("wardrobe"))
            flash(
                "令牌不正确。令牌在启动命令的输出里，也保存在工作区的 web-token 文件中。", "error"
            )
        return render_template("login.html", jobs=app.config["QUEUE"].counts())

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "backend": config.backend}

    # -- media ---------------------------------------------------------------
    @app.get("/media/<item_key>/<name>")
    def media(item_key: str, name: str):
        if not _hex(item_key) or not MEDIA_NAME.match(name):
            abort(404)
        folder = workspace_path / "items" / item_key
        for candidate in (folder / "photos" / name, folder / "evidence" / name):
            resolved = candidate.resolve()
            if resolved.is_file() and workspace_path in resolved.parents:
                return send_file(resolved)
        raise NotFound()

    # -- capture -------------------------------------------------------------
    @app.route("/capture", methods=["GET", "POST"])
    def capture():
        if request.method == "POST":
            inbox = workspace_path / "inbox" / secrets.token_hex(8)
            inbox.mkdir(parents=True)
            keys: list[str] = []
            error = None
            try:
                if request.form.get("mode") == "single":
                    for role in ROLES:
                        upload = request.files.get(role)
                        if upload and upload.filename:
                            upload.save(inbox / f"{role}.jpg")
                    if not (inbox / "main.jpg").is_file():
                        raise ValueError("主图是必需的")
                    item_dir = inbox / "item"
                    item_dir.mkdir()
                    for file in inbox.glob("*.jpg"):
                        file.replace(item_dir / file.name)
                    keys = _stage(workspace_path, inbox)
                else:
                    uploads = [f for f in request.files.getlist("photos") if f and f.filename]
                    if not uploads:
                        raise ValueError("请至少选择一张照片")
                    for index, upload in enumerate(uploads):
                        upload.save(inbox / f"{index:04d}.jpg")
                    keys = _stage(workspace_path, inbox)
            except Exception as exc:
                error = str(exc)
            finally:
                _remove_tree(inbox)
            if error:
                flash(f"导入失败：{error}", "error")
            else:
                for key in keys:
                    app.config["QUEUE"].enqueue("analyze", key)
                flash(f"已导入 {len(keys)} 件，已加入分析队列。", "ok")
            return redirect(url_for("review_list"))
        return render_template(
            "capture.html",
            **ctx(roles=ROLES, categories=[*CATEGORY_SLOTS, "other", "unknown"]),
        )

    # -- review --------------------------------------------------------------
    @app.get("/review")
    def review_list():
        queue = app.config["QUEUE"]
        items = []
        for folder in space.folders():
            state = space.state(folder)
            name = ""
            if (folder / "profile.json").is_file():
                try:
                    name = read(folder / "profile.json")["analysis"]["name"]
                except (KeyError, ValueError):
                    name = ""
            items.append(
                {
                    "key": folder.name,
                    "state": state,
                    "name": name,
                    "has_draft": (folder / "profile.json").is_file(),
                    "has_next": (folder / "profile.next.json").is_file(),
                    "job": queue.pending_for(folder.name),
                }
            )
        return render_template("review_list.html", **ctx(items=items))

    @app.get("/review/<item_key>")
    def review(item_key: str):
        folder = space.folder(item_key)
        mode = request.args.get("mode", "draft")
        draft_path = folder / ("profile.next.json" if mode == "next" else "profile.json")
        if not draft_path.is_file():
            abort(404)
        document = read(draft_path)
        try:
            styles_text = _styles_text(Profile.model_validate(document).analysis)
        except ValueError:
            styles_text = _styles_text_raw(document["analysis"])
        return render_template(
            "review.html",
            **ctx(
                key=folder.name,
                state=space.state(folder),
                mode=mode,
                document=document,
                analysis=document["analysis"],
                review=document.get("review", {}),
                photo_names=_photo_names(folder),
                evidence=workflow.evidence_manifest(folder),
                axes=AXES,
                axis_labels=AXIS_LABELS,
                steps=STEPS,
                styles_text=styles_text,
                categories=[*CATEGORY_SLOTS, "other", "unknown"],
                slots=SLOTS,
                thicknesses=THICKNESSES,
                roles=ROLES,
                job=app.config["QUEUE"].pending_for(folder.name),
                jobs_for_item=app.config["QUEUE"].for_item(folder.name),
            ),
        )

    @app.post("/review/<item_key>/save")
    def save_draft(item_key: str):
        folder = space.folder(item_key)
        mode = request.form.get("mode", "draft")
        path = folder / ("profile.next.json" if mode == "next" else "profile.json")
        if not path.is_file():
            abort(404)
        try:
            write(path, apply_form(read(path), request.form))
        except Exception as exc:
            flash(f"保存失败：{exc}", "error")
        else:
            flash("草稿已保存。", "ok")
        return redirect(url_for("review", item_key=item_key, mode=mode))

    @app.post("/review/<item_key>/approve")
    def approve(item_key: str):
        folder = space.folder(item_key)
        try:
            write(folder / "profile.json", apply_form(read(folder / "profile.json"), request.form))
            workflow.approve_one(folder, allow_unknown=bool(request.form.get("allow_unknown")))
        except Exception as exc:
            flash(f"批准失败：{exc}", "error")
            return redirect(url_for("review", item_key=item_key))
        flash("已批准。到衣橱页确认同步即可入库。", "ok")
        return redirect(url_for("review_list"))

    @app.post("/review/<item_key>/approve-next")
    def approve_next(item_key: str):
        folder = space.folder(item_key)
        try:
            write(
                folder / "profile.next.json",
                apply_form(read(folder / "profile.next.json"), request.form),
            )
            workflow.approve_next(folder, apply=True, config=config)
        except Exception as exc:
            flash(f"批准新版本失败：{exc}", "error")
            return redirect(url_for("review", item_key=item_key, mode="next"))
        flash("新版本已批准。", "ok")
        return redirect(url_for("item", item_id=space.state(folder)["item_id"]))

    @app.post("/review/<item_key>/reanalyze")
    def reanalyze(item_key: str):
        folder = space.folder(item_key)
        app.config["QUEUE"].enqueue("reanalyze", folder.name)
        flash("已加入重新分析队列；结果只会生成待审核的新版本。", "ok")
        return redirect(url_for("review", item_key=item_key, mode="next"))

    @app.post("/review/<item_key>/evidence")
    def evidence(item_key: str):
        folder = space.folder(item_key)
        role = request.form.get("role", "")
        upload = request.files.get("photo")
        if not upload or not upload.filename:
            flash("请选择照片。", "error")
            return redirect(url_for("review", item_key=item_key))
        temporary = workspace_path / "inbox" / f"{secrets.token_hex(6)}.jpg"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        try:
            upload.save(temporary)
            workflow.add_evidence(folder, role, temporary)
        except Exception as exc:
            flash(f"补充照片失败：{exc}", "error")
        else:
            flash("证据照片已保存；重新分析会生成待审核的新版本。", "ok")
        finally:
            temporary.unlink(missing_ok=True)
        return redirect(url_for("review", item_key=item_key, mode="next"))

    # -- wardrobe ------------------------------------------------------------
    @app.get("/")
    def wardrobe():
        filters = {
            "style": request.args.get("style") or None,
            "temp_c": _float(request.args.get("temp")),
            "maturity_min": _int(request.args.get("maturity_min")),
            "hardness_max": _int(request.args.get("hardness_max")),
            "premium_min": _int(request.args.get("premium_min")),
            "include_unavailable": bool(request.args.get("all")),
        }
        category = request.args.get("category") or None
        text = (request.args.get("q") or "").strip().lower()
        rows: list[dict] = []
        warning = None
        try:
            with open_session(config, workspace=workspace_path) as active:
                rows = active.store.catalog(**filters)
        except Exception as exc:
            warning = f"暂时读不到衣橱：{exc}"
        folders = space.by_item_id()
        if category:
            rows = [row for row in rows if row["type"] == category]
        if text:
            rows = [row for row in rows if text in (row["name"] or "").lower()]
        return render_template(
            "wardrobe.html",
            **ctx(
                rows=[{**row, "folder": folders.get(str(row["item_id"]))} for row in rows],
                filters=request.args,
                warning=warning,
                total=len(rows),
            ),
        )

    @app.get("/items/<item_id>")
    def item(item_id: str):
        folder = space.by_item_id().get(item_id)
        if folder is None:
            abort(404)
        state = space.state(folder)
        document = read(folder / "approved.json") if state.get("approved_hash") else None
        revisions = []
        if document:
            with open_session(config, workspace=workspace_path) as active:
                revisions = active.store.revisions(item_id)
        return render_template(
            "item.html",
            **ctx(
                item_id=item_id,
                key=folder.name,
                state=state,
                document=document,
                derived=document["derived"] if document else None,
                review=document["profile"].get("review", {}) if document else {},
                revisions=revisions,
                photo_names=_photo_names(folder),
                evidence=workflow.evidence_manifest(folder),
                has_next=(folder / "profile.next.json").is_file(),
                pending=app.config["QUEUE"].pending_for(folder.name),
            ),
        )

    @app.get("/items/<item_id>/json")
    def item_json(item_id: str):
        folder = space.by_item_id().get(item_id)
        if folder is None or not (folder / "approved.json").is_file():
            abort(404)
        payload = json.dumps(read(folder / "approved.json"), ensure_ascii=False, indent=2)
        return send_file(
            io.BytesIO(payload.encode("utf-8")),
            mimetype="application/json",
            as_attachment=True,
            download_name=f"{item_id}.json",
        )

    # -- jobs and export -----------------------------------------------------
    @app.get("/jobs")
    def jobs():
        queue = app.config["QUEUE"]
        return render_template("jobs.html", **ctx(jobs_list=queue.list(limit=50)))

    @app.post("/jobs/<int:job_id>/retry")
    def retry_job(job_id: int):
        app.config["QUEUE"].retry(job_id)
        flash("已重新排入队列。", "ok")
        return redirect(url_for("jobs"))

    @app.get("/export")
    def export():
        bundle = backup.export_bundle(workspace_path, config)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in bundle["files"].items():
                archive.writestr(name, data)
        buffer.seek(0)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        return send_file(
            buffer,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"wardrobe-backup-{stamp}.zip",
        )

    return app, space


def _photo_names(folder: Path) -> list[str]:
    names = {path.name for path in (folder / "photos").glob("*.jpg")}
    names |= {path.name for path in (folder / "evidence").glob("*.jpg")}
    return sorted(names)


def _stage(workspace: Path, inbox: Path) -> list[str]:
    """Stage whatever is inside ``inbox`` and return the created/reused keys."""
    keys = []
    for entry in sorted(inbox.iterdir()):
        discovered = discover_entry(entry)
        if not discovered:
            continue
        label, photos = discovered
        key, _ = stage_one(workspace, label, photos)
        keys.append(key)
    return keys


def _remove_tree(path: Path) -> None:
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            child.rmdir()
    path.rmdir()


def _float(value: str | None):
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def _int(value: str | None):
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def run(workspace_path: Path, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the app; non-loopback binds need ``WEB_ALLOW_REMOTE=1``."""
    import os

    if host not in {"127.0.0.1", "localhost", "::1"} and os.environ.get("WEB_ALLOW_REMOTE") != "1":
        raise SystemExit(
            "Refusing to bind a non-loopback address without WEB_ALLOW_REMOTE=1. "
            "Use a private network (Tailscale, WireGuard, SSH tunnel) and the token login."
        )
    app, space = create_app(workspace_path)
    print(f"Workspace : {space.path}")
    print(f"Backend   : {space.config.backend}")
    print(f"Open      : http://{host}:{port}/")
    print(f"Token     : {app.config['TOKEN']}  (also in {space.path / 'web-token'})")
    if app.config["DB_HOST"] is not None:
        print(
            "Database  : embedded, served by this process. Other commands may attach "
            f"with PGLITE_PORT={space.config.pglite_port}"
        )
    print("Press Ctrl+C to stop.")
    app.run(host=host, port=port, debug=False, use_reloader=False)
