"""Standalone demonstration on the embedded PGlite database.

The six synthetic garments go through the real pipeline: staged from colour
blocks, drafted, approved, synced into the embedded database of the demo
workspace, then searched through the catalog. No AI model and no Wardrowbe
instance are involved; synthetic colour blocks are NOT clothing photos.

Needs the PGlite host (Node.js and ``wardrobe-intel db install``):

    python examples/demo_pglite.py --workspace demo-db-workspace
"""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw

from wardrobe_intel import cli as wardrobe_intel
from wardrobe_intel.models import Profile
from wardrobe_intel.staging import lock, stage_one, write
from wardrobe_intel.storage import DatabaseConfig, LocalItems, ProfileStore, connect


def synthetic_photo(path: Path, color: str, index: int) -> Path:
    image = Image.new("RGB", (500, 650), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 480, 90), fill="#ffffff")
    draw.text((35, 43), f"SYNTHETIC DEMO {index} - NOT A PHOTO", fill="#000000")
    image.save(path)
    return path


def stage_samples(workspace: Path) -> list[str]:
    """Stage the six synthetic garments and write their draft profiles."""
    samples = json.loads(
        Path(__file__).with_name("sample_wardrobe.json").read_text(encoding="utf-8")
    )
    inbox = workspace / "synthetic"
    inbox.mkdir(parents=True)
    keys = []
    with lock(workspace):
        for index, document in enumerate(samples):
            profile = Profile.model_validate(document)
            color = profile.analysis.colors[0].hex
            photo = synthetic_photo(inbox / f"{index}.png", color, index)
            key, _ = stage_one(workspace, profile.analysis.name, {"main": photo})
            write(workspace / "items" / key / "profile.json", profile.model_dump(mode="json"))
            keys.append(key)
    return keys


def demo(workspace: Path) -> None:
    keys = stage_samples(workspace)
    print("\n== approve the six drafts and sync them into the embedded database ==")
    for arguments in (("approve", *keys), ("sync", "--apply"), ("db", "status")):
        code = wardrobe_intel.main(["--workspace", str(workspace), *arguments])
        if code:
            raise SystemExit(f"`wardrobe-intel {arguments[0]}` failed with exit code {code}")

    print("\n== catalog: 18 °C, old money >= 70, maturity >= 60, premium >= 75 ==")
    config = DatabaseConfig.for_workspace(workspace)
    with connect(config) as db:
        store = ProfileStore(db, LocalItems.connect(db).owner)
        hits = store.catalog(style="old_money", temp_c=18, maturity_min=60, premium_min=75)
        for row in hits:
            axes = (row["maturity"], row["visual_hardness"], row["premium_look"])
            print(f"  {row['name']}  {row['type']}  maturity/hardness/premium={axes}")

    print(f"\nDatabase kept in {config.pglite_data_dir}. Inspect it with e.g.")
    query = "select name, type from wardrobe_intel.catalog"
    print(f'  wardrobe-intel --workspace {workspace} db query "{query}"')
    print("Demo complete; this synthetic workspace must never be synced to a real wardrobe.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", type=Path, default=Path("demo-db-workspace"))
    arguments = parser.parse_args()
    if arguments.workspace.exists():
        raise SystemExit(
            "Choose a new demo-only directory (never use the real wardrobe workspace)."
        )
    demo(arguments.workspace)


if __name__ == "__main__":
    main()
