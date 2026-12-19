"""Private wardrobe data must never be committable.

The docs recommend ``--workspace .wardrobe``; a user may also choose a folder
named ``wardrobe`` or ``*-wardrobe``. Every one of those must be ignored.
"""

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

PRIVATE_NAMES = (
    ".wardrobe/",
    ".wardrobe/web-token",
    ".wardrobe/pglite-data/PG_VERSION",
    "workspace/",
    "wardrobe/",
    "wardrobe/photos/main.jpg",
    "my-wardrobe/",
    "demo-workspace/",
    "wardrobe-backup-20261219.zip",
    "backups/anything.zip",
)


def ignored(name: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--", name], cwd=REPO_ROOT, capture_output=True
    )
    return result.returncode == 0


@pytest.mark.parametrize("name", PRIVATE_NAMES)
def test_private_workspace_paths_are_ignored(name):
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert ignored(name), f"{name} is not ignored"


def test_public_files_are_not_ignored():
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    for name in ("README.md", "src/wardrobe_intel/web/app.py", "tests/test_gitignore.py"):
        assert not ignored(name), f"{name} should be tracked"
