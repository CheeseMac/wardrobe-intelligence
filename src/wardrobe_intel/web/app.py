"""Web application: mobile capture, review, wardrobe browser and jobs.

One process serves one workspace over loopback by default. Access requires the
single username/password login in ``<workspace>/web-auth.json`` (set with
``wardrobe-intel web-user set <name>``) or the token stored in
``<workspace>/web-token`` (printed by the serve command); the session cookie is
signed with ``<workspace>/web-secret``. Behind a reverse proxy path prefix the
app honours ``X-Forwarded-Prefix`` so every URL keeps the prefix. Every
mutating form carries a CSRF token, uploads are size-limited, there is no SQL
endpoint, no public database port and no media route without a session.
"""

from __future__ import annotations

import atexit
import contextlib
import hmac
import io
import json
import os
import re
import secrets
import time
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
from werkzeug.exceptions import HTTPException, NotFound
from werkzeug.middleware.proxy_fix import ProxyFix

from wardrobe_intel import backup, workflow
from wardrobe_intel.jobs import JobQueue, JobWorker
from wardrobe_intel.models import CATEGORY_SLOTS, Profile
from wardrobe_intel.session import open_session
from wardrobe_intel.staging import discover_entry, read, records, stage_one, write
from wardrobe_intel.storage import DatabaseConfig, PgliteConfig, PgliteHost, served_port

from . import auth as web_auth
from . import labels

AXES = ("maturity", "visual_hardness", "premium_look", "formality", "physical_stiffness")
AXIS_LABELS = {
    "maturity": ("年轻 / 童趣", "成熟 / 稳重"),
    "visual_hardness": ("柔和", "硬朗"),
    "premium_look": ("基础随意", "精致贵气"),
    "formality": ("居家运动", "正式礼服"),
    "physical_stiffness": ("柔软垂坠", "挺括刚硬"),
}
#: The five-step scale applies to the aesthetic axes only (a product decision).
STEPS = (0, 25, 50, 75, 100)
ROLES = ("main", "back", "detail", "label", "care")
SLOTS = ("top", "midlayer", "outerwear", "bottom", "onepiece", "shoes", "accessory", "unknown")
THICKNESSES = ("very_light", "light", "medium", "heavy", "very_heavy", "unknown")
EDITABLE_PHASES = {"staged", "draft"}
SYNCABLE_PHASES = {"approved", "uploading", "uploaded", "profile_saved", "native_patch_pending"}
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MEDIA_NAME = re.compile(r"^(main|back|detail|label|care)\.jpg$")
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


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
    """Style tags with a continuous 0-100 affinity (the model's own scale)."""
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
        if not 0 <= value <= 100:
            raise ValueError(f"风格亲和度必须在 0-100：{part}")
        tags.append({"tag": name, "affinity": value})
    return tags


def _user_evidence(detail: str = "reviewed in the web UI") -> dict:
    return {"source": "user", "confidence": 1.0, "detail": detail, "photo_role": "main"}


def _axis_value(form, axis: str):
    """The submitted five-step value plus the evidence that belongs to it."""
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
    return value, _user_evidence()


def _parse_colors(text: str, existing: dict[str, str | None]) -> list[dict]:
    """Colours as ``name`` or ``name:#rrggbb``; an unchanged name keeps its hex."""
    colors = []
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        name, _, hex_value = part.partition(":")
        name = name.strip().lower()
        hex_value = hex_value.strip()
        if HEX_COLOR.match(hex_value):
            colors.append({"name": name, "hex": hex_value.upper()})
        elif name in existing:
            colors.append({"name": name, "hex": existing[name]})
        else:
            colors.append({"name": name, "hex": None})
    return colors[:5]


def apply_form(document: dict, form) -> dict:
    """Merge the review form into a profile document; validation stays in Pydantic.

    Only what the reviewer actually changed is touched: an untouched axis keeps
    the model's value **and evidence**, an unchanged colour keeps its hex, and an
    unchanged style keeps its affinity and evidence.
    """
    analysis = document["analysis"]
    analysis["name"] = (form.get("name") or "").strip()

    category = form.get("category") or "unknown"
    if category != analysis["category"]:
        analysis["category"] = category
        analysis["category_evidence"] = _user_evidence("corrected in the web UI")
    analysis["slot"] = form.get("slot") or "unknown"

    existing_colors = {
        color["name"].lower(): color.get("hex") for color in analysis.get("colors", [])
    }
    analysis["colors"] = _parse_colors(form.get("colors", ""), existing_colors)

    analysis["pattern"] = (form.get("pattern") or "").strip() or None
    analysis["fit"] = (form.get("fit") or "").strip() or None

    thickness = form.get("thickness") or "unknown"
    if thickness != analysis["thickness"]:
        analysis["thickness"] = thickness
        analysis["thickness_evidence"] = _user_evidence("corrected in the web UI")

    for axis in AXES:
        current = analysis["aesthetics"].get(axis, {})
        # Model values are continuous (63, 18, ...) while the sliders have five
        # steps. An untouched model value is kept verbatim, with its evidence,
        # through an explicit "keep the model value" switch. "Not established"
        # wins over that switch when the reviewer ticks both.
        if (
            not form.get(f"{axis}_unknown")
            and form.get(f"{axis}_keep")
            and current.get("value") is not None
        ):
            continue
        submitted, evidence = _axis_value(form, axis)
        if submitted == current.get("value"):
            continue  # untouched: keep the model's evidence and confidence
        analysis["aesthetics"][axis] = {"value": submitted, "evidence": evidence}

    previous_styles = {tag["tag"]: tag for tag in analysis.get("styles", [])}
    styles = []
    for tag in _parse_styles(form.get("styles", "")):
        before = previous_styles.get(tag["tag"])
        if before is not None and before.get("affinity") == tag["affinity"]:
            styles.append(before)
        else:
            styles.append(
                {"tag": tag["tag"], "affinity": tag["affinity"], "evidence": _user_evidence()}
            )
    analysis["styles"] = styles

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
    csrf_enabled: bool = True,
):
    """Build the Flask app for one workspace. Returns ``(app, workspace)``."""
    workspace_path = Path(workspace_path).resolve()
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
    app.jinja_env.filters["zh"] = labels.zh
    app.jinja_env.filters["pct"] = labels.percent
    app.jinja_env.filters["photo_role"] = labels.photo_role
    app.jinja_env.globals["phase_label"] = labels.phase_label
    app.jinja_env.globals["style_names"] = labels.style_names
    app.jinja_env.globals["temp_range"] = labels.temp_range
    app.jinja_env.globals["phase_tone"] = lambda state: labels.tone(
        state.get("phase"), labels.PHASE_TONE
    )
    app.jinja_env.globals["job_tone"] = lambda status: labels.tone(status, labels.JOB_TONE)
    # A distinct cookie name keeps this app's session apart from other apps on
    # the same origin when it is mounted under a path prefix.
    app.config["SESSION_COOKIE_NAME"] = "wardrobe_session"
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
    app.config["CSRF_ENABLED"] = csrf_enabled
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    if os.environ.get("WEB_COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes"}:
        app.config["SESSION_COOKIE_SECURE"] = True
    # Behind nginx with a path prefix (X-Forwarded-Prefix); a no-op locally.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_prefix=1)
    if start_worker:
        app.config["WORKER"].start()

    def ctx(**extra):
        return {
            "jobs": app.config["QUEUE"].counts(),
            "backend": config.backend,
            **extra,
        }

    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        return session["csrf"]

    app.context_processor(lambda: {"csrf_token": csrf_token})

    @app.before_request
    def guard():
        if request.endpoint in {"login", "static", "healthz"}:
            return None
        if not session.get("authenticated"):
            # Keep the path prefix (when mounted under one) in the next target.
            target = request.root_path + request.path
            if request.query_string:
                target += "?" + request.query_string.decode("utf-8", "replace")
            return redirect(url_for("login", next=target))
        return None

    @app.before_request
    def csrf_guard():
        if not app.config["CSRF_ENABLED"] or request.method != "POST":
            return
        if request.endpoint == "login":  # the login form itself is the credential
            return
        sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            abort(400, description="CSRF token missing or invalid")
        return

    @app.errorhandler(413)
    def too_large(_error):
        return (
            "<!doctype html><meta charset='utf-8'>"
            "<p>上传内容过大（单次上限 64 MB）。请分批上传。</p>"
        ), 413

    # -- authentication ------------------------------------------------------
    def _next_target() -> str:
        """The ``next`` target when it stays inside this app, else the wardrobe."""
        target = request.args.get("next") or ""
        root = request.root_path
        if (
            target.startswith("/")
            and not target.startswith("//")
            and "\\" not in target
            and (not root or target == root or target.startswith(root + "/"))
        ):
            return target
        return url_for("wardrobe")

    def _login_success(identity: str):
        session.clear()
        session["authenticated"] = True
        session["identity"] = identity
        session["csrf"] = secrets.token_urlsafe(24)
        return redirect(_next_target())

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if "username" in request.form or "password" in request.form:
                username = (request.form.get("username") or "").strip()
                password = request.form.get("password") or ""
                matched = web_auth.check_login(workspace_path, username, password)
                if matched:
                    return _login_success(matched)
                time.sleep(0.5)  # slow down password guessing
                flash("用户名或密码不正确。", "error")
            else:
                given = request.form.get("token", "")
                if hmac.compare_digest(given, app.config["TOKEN"]):
                    return _login_success("token")
                flash(
                    "令牌不正确。令牌在启动命令的输出里，也保存在工作区的 web-token 文件中。",
                    "error",
                )
        if session.get("authenticated"):  # already signed in: no reason to stay here
            return redirect(_next_target())
        auth_configured = web_auth.load_auth(workspace_path) is not None
        return render_template(
            "login.html", jobs=app.config["QUEUE"].counts(), auth_configured=auth_configured
        )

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
            failures: list[str] = []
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
                else:
                    uploads = [f for f in request.files.getlist("photos") if f and f.filename]
                    if not uploads:
                        raise ValueError("请至少选择一张照片")
                    for index, upload in enumerate(uploads):
                        upload.save(inbox / f"{index:04d}.jpg")
                keys, failures = _stage(workspace_path, inbox)
            except HTTPException:
                raise  # 413 and friends keep their status code
            except Exception as exc:
                error = str(exc)
            finally:
                _remove_tree(inbox)
            # Every successfully staged item is queued, even if a sibling failed.
            for key in keys:
                app.config["QUEUE"].enqueue("analyze", key)
            if error:
                flash(f"导入失败：{error}", "error")
            elif keys:
                note = f"已导入 {len(keys)} 件，已加入分析队列。"
                if failures:
                    note += f" {len(failures)} 张照片无法使用：" + "；".join(failures[:3])
                flash(note, "ok" if not failures else "error")
            else:
                flash("没有可导入的照片。", "error")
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
            has_draft = (folder / "profile.json").is_file()
            has_next = (folder / "profile.next.json").is_file()
            # A staged item without a draft and without any job was interrupted
            # (upload died, or the queue was lost): analyse it now.
            if (
                state["phase"] == "staged"
                and not has_draft
                and queue.pending_for(folder.name) is None
                and not queue.for_item(folder.name)
            ):
                queue.enqueue("analyze", folder.name)
            if state["phase"] == "synced" and not has_next:
                continue  # done; it lives on the wardrobe page
            name = ""
            if has_draft:
                try:
                    name = read(folder / "profile.json")["analysis"]["name"]
                except (KeyError, ValueError):
                    name = ""
            items.append(
                {
                    "key": folder.name,
                    "state": state,
                    "name": name,
                    "has_draft": has_draft,
                    "has_next": has_next,
                    "job": queue.pending_for(folder.name),
                }
            )
        return render_template("review_list.html", **ctx(items=items))

    @app.get("/review/<item_key>")
    def review(item_key: str):
        folder = space.folder(item_key)
        state = space.state(folder)
        mode = request.args.get("mode", "draft")
        draft_path = folder / ("profile.next.json" if mode == "next" else "profile.json")
        if not draft_path.is_file():
            if mode == "next" and state.get("item_id"):
                return render_template(
                    "review_next_empty.html",
                    **ctx(
                        key=folder.name,
                        state=state,
                        photo_names=_photo_names(folder),
                        evidence=workflow.evidence_manifest(folder),
                        roles=ROLES,
                        job=app.config["QUEUE"].pending_for(folder.name),
                        jobs_for_item=app.config["QUEUE"].for_item(folder.name),
                    ),
                )
            if mode == "draft" and state["phase"] in EDITABLE_PHASES:
                # The photo is staged but no draft exists yet: the analysis job
                # is queued/running, failed, or was never run. Show why instead
                # of a bare 404, with a way to queue it again.
                return render_template(
                    "review_empty.html",
                    **ctx(
                        key=folder.name,
                        state=state,
                        photo_names=_photo_names(folder),
                        job=app.config["QUEUE"].pending_for(folder.name),
                        jobs_for_item=app.config["QUEUE"].for_item(folder.name),
                    ),
                )
            abort(404)
        document = read(draft_path)
        try:
            styles_text = _styles_text(Profile.model_validate(document).analysis)
        except ValueError:
            styles_text = _styles_text_raw(document["analysis"])
        editable = mode == "next" or state["phase"] in EDITABLE_PHASES
        return render_template(
            "review.html",
            **ctx(
                key=folder.name,
                state=state,
                mode=mode,
                editable=editable,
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

    @app.post("/review/<item_key>/analyze")
    def analyze_now(item_key: str):
        folder = space.folder(item_key)
        state = space.state(folder)
        if state["phase"] not in EDITABLE_PHASES:
            flash("已批准或已入库的档案请用“重新分析”生成新版本。", "error")
            return redirect(url_for("review", item_key=item_key))
        app.config["QUEUE"].enqueue("analyze", folder.name)
        flash("已加入分析队列。", "ok")
        return redirect(url_for("review", item_key=item_key))

    @app.post("/review/<item_key>/save")
    def save_draft(item_key: str):
        folder = space.folder(item_key)
        state = space.state(folder)
        mode = request.form.get("mode", "draft")
        if mode == "draft" and state["phase"] not in EDITABLE_PHASES:
            flash("已批准或已入库的档案受保护；请在“新版本”页修改。", "error")
            target = "next" if state.get("item_id") else "draft"
            return redirect(url_for("review", item_key=item_key, mode=target))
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
        state = space.state(folder)
        if state["phase"] not in EDITABLE_PHASES:
            flash("这个物品已经批准，不能重复批准。", "error")
            return redirect(url_for("review", item_key=item_key))
        try:
            write(folder / "profile.json", apply_form(read(folder / "profile.json"), request.form))
            workflow.approve_one(folder, allow_unknown=bool(request.form.get("allow_unknown")))
        except Exception as exc:
            flash(f"批准失败：{exc}", "error")
            return redirect(url_for("review", item_key=item_key))
        flash("已批准。可以在审核页直接同步入库，或点“同步已批准”。", "ok")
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

    # -- sync ----------------------------------------------------------------
    def _sync_keys(keys: list[str]) -> tuple[int, list[str]]:
        synced = 0
        errors: list[str] = []
        if not keys:
            return synced, errors
        with open_session(config, workspace=workspace_path) as active:
            for key in keys:
                folder = workspace_path / "items" / key
                try:
                    workflow.sync_one(
                        folder, active.items, active.store, True, target=config.backend
                    )
                except Exception as exc:
                    errors.append(f"{key[:8]}: {exc}")
                else:
                    synced += 1
        return synced, errors

    @app.post("/review/<item_key>/sync")
    def sync_item(item_key: str):
        folder = space.folder(item_key)
        state = space.state(folder)
        if state["phase"] == "synced":
            flash("这件衣物已经入库。", "ok")
            return redirect(url_for("wardrobe"))
        if state["phase"] not in SYNCABLE_PHASES or not state.get("approved_hash"):
            flash("先批准这份档案，再同步入库。", "error")
            return redirect(url_for("review", item_key=item_key))
        synced, errors = _sync_keys([folder.name])
        if errors:
            flash(f"同步失败：{errors[0]}", "error")
            return redirect(url_for("review", item_key=item_key))
        flash(f"已入库 {synced} 件。", "ok")
        return redirect(url_for("wardrobe"))

    @app.post("/sync")
    def sync_all():
        keys = [
            folder.name
            for folder in space.folders()
            if space.state(folder)["phase"] in SYNCABLE_PHASES
            and space.state(folder).get("approved_hash")
        ]
        synced, errors = _sync_keys(keys)
        if errors:
            flash(
                f"已入库 {synced} 件；{len(errors)} 件失败："
                + "；".join(error[:80] for error in errors[:3]),
                "error",
            )
        else:
            flash(f"已入库 {synced} 件。", "ok")
        return redirect(url_for("review_list"))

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
            # The model's category (trench, trousers...), not the native item type
            # the stand-in table stores (coat, pants).
            rows = [row for row in rows if (row.get("category") or row["type"]) == category]
        if text:
            rows = [row for row in rows if text in (row["name"] or "").lower()]
        return render_template(
            "wardrobe.html",
            **ctx(
                rows=[{**row, "folder": folders.get(str(row["item_id"]))} for row in rows],
                filters=request.args,
                warning=warning,
                total=len(rows),
                style_options=labels.STYLE_OPTIONS,
                category_options=labels.CATEGORY_OPTIONS,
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


def _stage(workspace: Path, inbox: Path) -> tuple[list[str], list[str]]:
    """Stage everything inside ``inbox``; return ``(keys, failures)``.

    One corrupt file must not discard the photos that were staged successfully.
    """
    keys: list[str] = []
    failures: list[str] = []
    for entry in sorted(inbox.iterdir()):
        try:
            discovered = discover_entry(entry)
            if not discovered:
                continue
            label, photos = discovered
            key, _ = stage_one(workspace, label, photos)
            keys.append(key)
        except Exception as exc:
            failures.append(f"{entry.name}: {exc}")
    return keys, failures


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
    """Serve the app with Waitress; non-loopback binds need ``WEB_ALLOW_REMOTE=1``."""
    if host not in {"127.0.0.1", "localhost", "::1"} and os.environ.get("WEB_ALLOW_REMOTE") != "1":
        raise SystemExit(
            "Refusing to bind a non-loopback address without WEB_ALLOW_REMOTE=1. "
            "Use a private network (Tailscale, WireGuard, SSH tunnel) and the token login."
        )
    app, space = create_app(workspace_path)
    login = web_auth.load_auth(space.path)
    print(f"Workspace : {space.path}")
    print(f"Backend   : {space.config.backend}")
    print(f"Open      : http://{host}:{port}/")
    if login:
        print(f"Login     : user {login['username']} (password hash in {web_auth.AUTH_FILE})")
    else:
        print(f"Token     : {app.config['TOKEN']}  (also in {space.path / 'web-token'})")
    if app.config["DB_HOST"] is not None:
        print(
            "Database  : embedded, served by this process. Other commands may attach "
            f"with PGLITE_PORT={space.config.pglite_port}"
        )
    print("Press Ctrl+C to stop.")
    from waitress import serve

    threads = int(os.environ.get("WEB_THREADS", "4") or 4)
    serve(app, host=host, port=port, threads=threads)
