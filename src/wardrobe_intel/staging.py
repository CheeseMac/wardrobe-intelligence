import hashlib
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

ROLES = ("main", "back", "detail", "label", "care")
EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_FILE = 30 * 1024 * 1024
MAX_PIXELS = 45_000_000


def digest(obj):
    return hashlib.sha256(
        json.dumps(
            obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def lock(workspace):
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    p = workspace / ".write-lock"
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as e:
        raise RuntimeError(
            "workspace locked; remove stale .write-lock only after checking process"
        ) from e
    try:
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        yield
    finally:
        p.unlink(missing_ok=True)


def discover_entry(p):
    if p.is_symlink():
        return None
    if p.is_file() and p.suffix.lower() in EXTS:
        return p.stem, {"main": p}
    if not p.is_dir():
        return None
    photos = {}
    for x in sorted(p.iterdir()):
        if x.is_symlink() or not x.is_file() or x.suffix.lower() not in EXTS:
            continue
        role = x.stem.lower()
        if role == "front":
            role = "main"
        if role not in ROLES:
            raise ValueError(f"{x}: unknown role; use main/back/detail/label/care")
        if role in photos:
            raise ValueError(f"{p}: duplicate {role} image")
        photos[role] = x
    if photos:
        if "main" not in photos:
            raise ValueError(f"{p}: main image required")
        return p.name, {role: photos[role] for role in ROLES if role in photos}
    return None


def discover(inbox):
    for p in sorted(inbox.iterdir()):
        entry = discover_entry(p)
        if entry:
            yield entry


def normalize(src, dst, role):
    if src.stat().st_size > MAX_FILE:
        raise ValueError("source exceeds 30 MB")
    with Image.open(src) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("source exceeds 45 megapixels")
        im = ImageOps.exif_transpose(im)
        if "A" in im.getbands() or "transparency" in im.info:
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            bg.alpha_composite(rgba)
            im = bg.convert("RGB")
        else:
            im = im.convert("RGB")
        limit = 2400 if role in {"label", "care", "detail"} else 1600
        im.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        im.save(dst, format="JPEG", quality=92, optimize=True)  # no EXIF passed


def stage_one(workspace, label, photos):
    hashes = {role: hash_file(p) for role, p in photos.items()}
    key = hashes["main"]
    base = workspace / "items"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = base / key
    if folder.exists():
        state = read(folder / "state.json")
        old = {k: v["original_sha256"] for k, v in state["photos"].items()}
        if hashes != old:
            raise ValueError(
                "same main image but changed evidence: keep original draft; "
                "use a new main or manually reconcile"
            )
        return key, False
    tmp = Path(tempfile.mkdtemp(prefix=".stage-", dir=base))
    try:
        (tmp / "photos").mkdir()
        image_meta = {}
        for role, p in photos.items():
            dest = tmp / "photos" / (role + ".jpg")
            normalize(p, dest, role)
            image_meta[role] = {"original_sha256": hashes[role], "jpeg_sha256": hash_file(dest)}
        write(
            tmp / "state.json",
            {
                "source_key": key,
                "label": label,
                "photos": image_meta,
                "item_id": None,
                "owner_id": None,
                "approved_hash": None,
                "phase": "staged",
            },
        )
        os.rename(tmp, folder)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
    return key, True


def records(workspace, ids=()):
    base = workspace / "items"
    if not base.exists():
        return []
    all_dirs = sorted(p for p in base.iterdir() if p.is_dir() and (p / "state.json").exists())
    if not ids:
        return all_dirs
    result = []
    for prefix in ids:
        if not prefix or not all(c in "0123456789abcdef" for c in prefix.lower()):
            raise ValueError("use a hexadecimal source key/prefix")
        matches = [p for p in all_dirs if p.name.startswith(prefix.lower())]
        if len(matches) != 1:
            raise ValueError(f"missing or ambiguous id: {prefix}")
        if matches[0] not in result:
            result.append(matches[0])
    return result


def photo_paths(folder, state):
    paths = {}
    for role, meta in state["photos"].items():
        if role not in ROLES:
            raise ValueError("invalid photo role")
        p = folder / "photos" / (role + ".jpg")
        if hash_file(p) != meta["jpeg_sha256"]:
            raise ValueError("staged image changed; refuse to sync")
        paths[role] = p
    return paths
