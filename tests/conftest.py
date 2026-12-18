"""Shared fixtures: sample data, synthetic photos, staged items and an isolated environment."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from wardrobe_intel.staging import stage_one, write
from wardrobe_intel.storage import PgliteConfig, PgliteHost, PgliteHostError

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Environment variables that would change where data goes or what is contacted.
ISOLATED_ENV = (
    "DB_BACKEND",
    "PGLITE_PORT",
    "PGLITE_DATA_DIR",
    "DATABASE_URL",
    "WARDROWBE_BASE_URL",
    "WARDROWBE_TOKEN",
    "WARDROWBE_USER_ID",
    "AI_BASE_URL",
    "AI_API_KEY",
    "AI_VISION_MODEL",
    "AI_JSON_MODE",
    "ALLOW_REMOTE_VISION",
)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    """Keep the developer's real ``.env`` and shell settings out of every test."""
    import wardrobe_intel.cli as cli

    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    for name in ISOLATED_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def pglite_host() -> Iterator[PgliteHost]:
    """One in-memory PGlite instance shared by the whole session.

    Tests marked ``pglite`` need the bundled host (Node.js and
    ``wardrobe-intel db install``). Without it they are skipped with the
    reason, unless ``WI_REQUIRE_PGLITE=1`` is set (CI), which turns the skip
    into a failure.
    """
    host = PgliteHost(PgliteConfig())
    try:
        host.start()
    except PgliteHostError as error:
        if os.environ.get("WI_REQUIRE_PGLITE"):
            raise
        pytest.skip(f"PGlite host unavailable: {error}")
    yield host
    host.stop()


@pytest.fixture(scope="session")
def examples() -> Path:
    return REPO_ROOT / "examples"


@pytest.fixture
def sample_profile(examples):
    """Loader returning a fresh copy of ``examples/sample_profile.json``."""

    def load() -> dict:
        return json.loads((examples / "sample_profile.json").read_text(encoding="utf-8"))

    return load


@pytest.fixture(scope="session")
def sample_wardrobe(examples) -> list[dict]:
    """The six synthetic garments of ``examples/sample_wardrobe.json``."""
    return json.loads((examples / "sample_wardrobe.json").read_text(encoding="utf-8"))


@pytest.fixture
def photo():
    """``photo(path, color)`` writes a small solid-colour JPEG/PNG and returns the path."""

    def make(path: Path, color: str = "white") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (100, 120), color).save(path)
        return path

    return make


@pytest.fixture
def staged(tmp_path, photo, sample_profile):
    """``staged()`` stages one item in ``tmp_path/workspace`` with a draft profile.

    Returns ``(item folder, main photo)``.
    """

    def make(profile: dict | None = None):
        workspace = tmp_path / "workspace"
        source = photo(tmp_path / "main.png")
        key, _ = stage_one(workspace, "test", {"main": source})
        folder = workspace / "items" / key
        write(folder / "profile.json", profile if profile is not None else sample_profile())
        return folder, source

    return make
