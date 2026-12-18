"""Fifty synthetic garments through the whole pipeline (no model involved)."""

import contextlib
import io
import json

import pytest
from PIL import Image

from wardrobe_intel.cli import main as cli
from wardrobe_intel.staging import write

pytestmark = pytest.mark.pglite


def run(*arguments: str) -> tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = cli(list(arguments))
    return code, buffer.getvalue()


def test_fifty_synthetic_garments(tmp_path, sample_profile):
    workspace = tmp_path / "wardrobe"
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True)
    for index in range(50):
        color = f"#{index:02x}{(index * 7) % 256:02x}{(index * 13) % 256:02x}"
        Image.new("RGB", (32, 40), color).save(inbox / f"{index:03d}.png")

    code, out = run("--workspace", str(workspace), "stage", str(inbox))
    assert code == 0, out
    folders = sorted((workspace / "items").iterdir())
    assert len(folders) == 50
    for index, folder in enumerate(folders):
        document = sample_profile()
        document["analysis"]["name"] = f"合成衣物 {index:02d}"
        write(folder / "profile.json", document)

    keys = [folder.name for folder in folders]
    code, out = run("--workspace", str(workspace), "approve", *keys)
    assert code == 0, out
    code, out = run("--workspace", str(workspace), "sync", "--apply")
    assert code == 0, out

    code, out = run("--workspace", str(workspace), "db", "status")
    assert code == 0 and "items=50 profiles=50 revisions=50" in out, out
    code, out = run("--workspace", str(workspace), "db", "catalog", "--limit", "100", "--json")
    assert code == 0, out
    rows = json.loads(out)
    assert len(rows) == 50
    assert {row["name"] for row in rows} == {f"合成衣物 {index:02d}" for index in range(50)}
