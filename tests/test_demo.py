"""The example scripts run end to end on synthetic data (no model involved)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import ISOLATED_ENV

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_example(script: str, workspace: Path) -> subprocess.CompletedProcess[str]:
    """Run ``examples/<script>`` in a clean environment, as a developer would from a terminal."""
    env = {key: value for key, value in os.environ.items() if key not in ISOLATED_ENV}
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "examples" / script), "--workspace", str(workspace)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
        env={**env, "PYTHONIOENCODING": "utf-8", "PYTHON_DOTENV_DISABLED": "1"},
    )


def test_offline_demo(tmp_path):
    result = run_example("demo.py", tmp_path / "demo")
    assert result.returncode == 0, result.stderr
    # Progress lines come first, then the JSON ranking, then the closing notice.
    start = result.stdout.index("\n[\n") + 1
    outfits = json.loads(result.stdout[start : result.stdout.index("\nOffline demo complete")])
    assert 1 <= len(outfits) <= 5
    assert all(set(outfit) == {"item_ids", "parts", "score", "coverage"} for outfit in outfits)
    assert "DO NOT sync this synthetic workspace" in result.stdout

    items = list((tmp_path / "demo" / "items").iterdir())
    assert len(items) == 6
    assert all((item / "approved.json").exists() for item in items)  # every profile approved
    assert (tmp_path / "demo" / "demo_outfits.json").exists()
    # Synthetic colour blocks are labelled as such.
    assert len(list((tmp_path / "demo" / "synthetic").glob("*.png"))) == 6


def test_offline_demo_refuses_to_reuse_a_directory(tmp_path):
    assert run_example("demo.py", tmp_path / "demo").returncode == 0
    again = run_example("demo.py", tmp_path / "demo")
    assert (
        again.returncode != 0 and "Choose a new demo-only directory" in again.stderr + again.stdout
    )


@pytest.mark.pglite
def test_database_demo(tmp_path, pglite_host):
    result = run_example("demo_pglite.py", tmp_path / "demo-db")
    assert result.returncode == 0, result.stderr + result.stdout
    assert "synced=6" in result.stdout and "Demo complete" in result.stdout
    catalog_section = result.stdout.split("== catalog")[1]
    assert "米白针织衫" in catalog_section and "深蓝直筒牛仔裤" not in catalog_section
    assert (tmp_path / "demo-db" / "pglite-data" / "PG_VERSION").is_file()
