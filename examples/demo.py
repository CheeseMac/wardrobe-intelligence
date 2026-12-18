"""Offline demonstration of the ranking prototype (no AI, no database).

Synthetic colour blocks are NOT clothing photos. For the same garments going
through the embedded database see ``demo_pglite.py``.
"""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw

from wardrobe_intel.models import Profile
from wardrobe_intel.outfit import Garment, Request, rank
from wardrobe_intel.staging import lock, stage_one, write
from wardrobe_intel.workflow import approve_one


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("demo-workspace"))
    args = ap.parse_args()
    if args.workspace.exists():
        raise SystemExit(
            "Choose a new demo-only directory (never use the real wardrobe workspace)."
        )
    samples = json.loads(
        Path(__file__).with_name("sample_wardrobe.json").read_text(encoding="utf-8")
    )
    args.workspace.mkdir()
    inbox = args.workspace / "synthetic"
    inbox.mkdir()
    garments = []
    with lock(args.workspace):
        for i, doc in enumerate(samples):
            p = Profile.model_validate(doc)
            a = p.analysis
            im = Image.new("RGB", (500, 650), a.colors[0].hex)
            draw = ImageDraw.Draw(im)
            draw.rectangle((20, 20, 480, 90), fill="#ffffff")
            draw.text((35, 43), f"SYNTHETIC DEMO {i + 1} - NOT A PHOTO", fill="#000000")
            src = inbox / f"{i}.png"
            im.save(src)
            key, _ = stage_one(args.workspace, a.name, {"main": src})
            folder = args.workspace / "items" / key
            write(folder / "profile.json", p.model_dump(mode="json"))
            approve_one(folder)
            garments.append(Garment(key, p))
    results = rank(garments, Request(temperature_c=18), limit=5)
    write(args.workspace / "demo_outfits.json", results)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    print("Offline demo complete; DO NOT sync this synthetic workspace to your real wardrobe.")
    print(
        "Database path on the same garments: python examples/demo_pglite.py --workspace <new dir>"
    )


if __name__ == "__main__":
    main()
