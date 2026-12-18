"""Profile schema: strictness, unknown handling and the review gates."""

import pytest
from pydantic import ValidationError

from wardrobe_intel.models import Analysis, Profile


def test_sample_validates(sample_profile):
    profile = Profile.model_validate(sample_profile())
    assert profile.analysis.category == "sweater"
    assert profile.review.composition_verified is False


def test_axis_unknown_and_range(sample_profile):
    document = sample_profile()
    document["analysis"]["aesthetics"]["maturity"]["value"] = 101
    with pytest.raises(ValidationError):
        Profile.model_validate(document)
    document["analysis"]["aesthetics"]["maturity"]["value"] = None
    with pytest.raises(ValidationError):  # unknown needs confidence 0
        Profile.model_validate(document)
    document["analysis"]["aesthetics"]["maturity"]["evidence"]["confidence"] = 0
    assert Profile.model_validate(document).analysis.aesthetics.maturity.value is None


def test_confident_unknown_is_rejected(sample_profile):
    document = sample_profile()
    axis = document["analysis"]["aesthetics"]["physical_stiffness"]
    axis["value"] = None
    axis["evidence"]["confidence"] = 0.4
    with pytest.raises(ValidationError, match="confidence"):
        Profile.model_validate(document)


def test_extra_fields_are_forbidden(sample_profile):
    document = sample_profile()
    document["analysis"]["price"] = 199
    with pytest.raises(ValidationError):
        Profile.model_validate(document)
    document = sample_profile()
    document["review"]["washed_by_ai"] = True
    with pytest.raises(ValidationError):
        Profile.model_validate(document)


def test_no_invented_percentages_or_care(sample_profile):
    document = sample_profile()
    document["analysis"]["material"]["label_composition"] = [{"fiber": "wool", "percent": 100}]
    with pytest.raises(ValidationError):  # percentages need the transcribed label text
        Profile.model_validate(document)
    document = sample_profile()
    document["review"]["care_instructions_confirmed"] = "machine wash 40"
    with pytest.raises(ValidationError):  # confirmed care needs a verified care label
        Profile.model_validate(document)


def test_composition_must_total_100(sample_profile):
    document = sample_profile()
    material = document["analysis"]["material"]
    material["composition_label_text"] = "80% wool 15% nylon"
    material["label_composition"] = [
        {"fiber": "wool", "percent": 80},
        {"fiber": "nylon", "percent": 15},
    ]
    with pytest.raises(ValidationError, match="100"):
        Profile.model_validate(document)
    material["label_composition"][1]["percent"] = 20
    assert len(Profile.model_validate(document).analysis.material.label_composition) == 2


def test_verification_requires_evidence(sample_profile):
    document = sample_profile()
    document["review"]["composition_verified"] = True
    with pytest.raises(ValidationError, match="label text"):
        Profile.model_validate(document)
    document = sample_profile()
    document["review"]["care_label_verified"] = True
    with pytest.raises(ValidationError, match="label"):
        Profile.model_validate(document)


def test_duplicate_style_tags_rejected(sample_profile):
    document = sample_profile()
    tag = document["analysis"]["styles"][0]
    document["analysis"]["styles"].append({**tag, "affinity": 10})
    with pytest.raises(ValidationError, match="duplicate"):
        Profile.model_validate(document)


def test_analysis_is_the_model_output_contract(sample_profile):
    """The vision model must return exactly an Analysis; review fields never come from it."""
    analysis = Analysis.model_validate(sample_profile()["analysis"])
    assert not hasattr(analysis, "review")
    with pytest.raises(ValidationError):
        Analysis.model_validate({**analysis.model_dump(), "review": {}})


def test_category_and_slot_must_agree(sample_profile):
    cases = (
        ({"category": "jeans", "slot": "top"}, "cannot occupy slot"),
        ({"category": "dress", "slot": "top"}, "cannot occupy slot"),
        ({"category": "shoes", "slot": "bottom"}, "cannot occupy slot"),
        ({"category": "coat", "slot": "midlayer"}, "cannot occupy slot"),
    )
    for update, message in cases:
        document = sample_profile()
        document["analysis"].update(update)
        with pytest.raises(ValidationError, match=message):
            Profile.model_validate(document)


def test_unknown_category_cannot_claim_a_slot(sample_profile):
    document = sample_profile()
    document["analysis"].update(category="unknown", slot="midlayer")
    with pytest.raises(ValidationError, match="unknown category"):
        Profile.model_validate(document)
    document["analysis"]["slot"] = "unknown"
    assert Profile.model_validate(document).analysis.slot == "unknown"


def test_known_category_may_leave_the_slot_unknown(sample_profile):
    document = sample_profile()
    document["analysis"]["slot"] = "unknown"
    assert Profile.model_validate(document).analysis.slot == "unknown"


def test_other_category_accepts_any_slot(sample_profile):
    for slot in ("top", "midlayer", "outerwear", "bottom", "onepiece", "shoes", "accessory"):
        document = sample_profile()
        document["analysis"].update(category="other", slot=slot)
        Profile.model_validate(document)
