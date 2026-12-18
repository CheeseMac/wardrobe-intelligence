"""Local staging: photo discovery, normalisation, deduplication and tamper detection."""

import pytest
from PIL import Image

from wardrobe_intel import staging
from wardrobe_intel.staging import (
    discover,
    discover_entry,
    hash_file,
    normalize,
    photo_paths,
    read,
    stage_one,
    write,
)


def test_no_duplicate_stage_and_tamper(staged, photo):
    folder, source = staged()
    key, created = stage_one(folder.parents[1], "test", {"main": source})
    assert key == folder.name and not created  # same main photo -> same item
    with pytest.raises(ValueError, match="changed evidence"):
        stage_one(folder.parents[1], "test", {"main": source, "back": source})

    state = read(folder / "state.json")
    assert state["phase"] == "staged" and state["item_id"] is None
    photo(folder / "photos" / "main.jpg", "red")
    with pytest.raises(ValueError, match="staged image changed"):
        photo_paths(folder, state)


def test_group_with_several_roles(tmp_path, photo):
    garment = tmp_path / "garment"
    garment.mkdir()
    photo(garment / "front.png")
    photo(garment / "label.png")
    photo(garment / "care.png")
    result = list(discover(tmp_path))
    assert len(result) == 1 and set(result[0][1]) == {"main", "label", "care"}
    # Roles come back in canonical order whatever the file names sort as.
    assert list(result[0][1]) == ["main", "label", "care"]


def test_discovery_rules(tmp_path, photo):
    only_back = tmp_path / "only-back"
    only_back.mkdir()
    photo(only_back / "back.jpg")
    with pytest.raises(ValueError, match="main image required"):
        discover_entry(only_back)

    twice = tmp_path / "twice"
    photo(twice / "main.jpg")
    photo(twice / "front.png")  # front is an alias of main
    with pytest.raises(ValueError, match="duplicate main"):
        discover_entry(twice)

    odd_role = tmp_path / "odd-role"
    photo(odd_role / "main.jpg")
    photo(odd_role / "washed.jpg")
    with pytest.raises(ValueError, match="unknown role"):
        discover_entry(odd_role)

    assert discover_entry(tmp_path / "missing") is None
    (tmp_path / "notes.txt").write_text("not a photo")
    assert discover_entry(tmp_path / "notes.txt") is None


def test_flat_files_are_one_item_each(tmp_path, photo):
    photo(tmp_path / "0001.jpg")
    photo(tmp_path / "0002.png")
    (tmp_path / "notes.txt").write_text("ignore me")
    photo(tmp_path / "0003.webp")
    found = list(discover(tmp_path))
    assert [label for label, _ in found] == ["0001", "0002", "0003"]  # webp is supported too
    assert all(list(roles) == ["main"] for _, roles in found)


def test_normalize_strips_metadata_and_downscales(tmp_path):
    source = tmp_path / "big.png"
    Image.new("RGB", (4000, 3000), "navy").save(source)
    main, label = tmp_path / "main.jpg", tmp_path / "label.jpg"
    normalize(source, main, "main")
    normalize(source, label, "label")  # evidence photos keep more resolution
    with Image.open(main) as image:
        assert max(image.size) == 1600
        assert not image.getexif()
    with Image.open(label) as image:
        assert max(image.size) == 2400
    assert hash_file(main) != hash_file(label)


def test_source_limits(tmp_path, photo, monkeypatch):
    huge = tmp_path / "huge.jpg"
    huge.write_bytes(b"\0" * (staging.MAX_FILE + 1))
    with pytest.raises(ValueError, match="30 MB"):
        normalize(huge, tmp_path / "out.jpg", "main")
    small = photo(tmp_path / "small.png")
    monkeypatch.setattr(staging, "MAX_PIXELS", 1_000)  # keep the test cheap
    with pytest.raises(ValueError, match="megapixels"):
        normalize(small, tmp_path / "out.jpg", "main")


def test_workspace_write_is_atomic(tmp_path):
    target = tmp_path / "nested" / "state.json"
    write(target, {"a": 1})
    assert read(target) == {"a": 1}
    write(target, {"a": 2})
    assert read(target) == {"a": 2}
    assert not [path for path in target.parent.iterdir() if path.name.startswith(".tmp-")]


def test_transparent_images_are_flattened_on_white(tmp_path):
    source = tmp_path / "alpha.png"
    Image.new("RGBA", (10, 10), (255, 0, 0, 0)).save(source)  # fully transparent
    target = tmp_path / "main.jpg"
    normalize(source, target, "main")
    with Image.open(target) as image:
        assert image.mode == "RGB"
        assert image.getpixel((5, 5)) == (255, 255, 255)
