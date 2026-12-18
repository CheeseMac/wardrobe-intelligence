"""Deterministic rules: temperature range, seasons, care state, storage advice, review flags."""

import pytest
from pydantic import ValidationError

from wardrobe_intel.models import Profile
from wardrobe_intel.rules import derive, load_config


def test_sample_derivation(sample_profile):
    derived = derive(Profile.model_validate(sample_profile()))
    assert derived["temperature"] == {
        "min_c": 10,
        "max_c": 22,
        "source": "heuristic",
        "context": load_config("thermal_rules.json")["description"],
    }
    assert derived["seasons"] == ["spring", "autumn"]
    assert derived["care"] == {"state": "check_label", "instructions": None}
    assert "折叠" in derived["storage_advice"]
    assert derived["rule_version"] == "thermal-heuristic-v1"


def test_user_temperature_override_wins(sample_profile):
    document = sample_profile()
    document["review"].update(temp_min_c=5, temp_max_c=15)
    derived = derive(Profile.model_validate(document))
    assert (derived["temperature"]["min_c"], derived["temperature"]["source"]) == (5, "user")
    document["review"]["temp_min_c"] = 17
    with pytest.raises(ValidationError):  # inverted range
        Profile.model_validate(document)


def test_only_verified_care_becomes_instructions(sample_profile):
    document = sample_profile()
    document["analysis"]["care_label_text"] = "do not tumble dry"
    document["review"].update(care_label_verified=True, care_instructions_confirmed="不可滚筒烘干")
    care = derive(Profile.model_validate(document))["care"]
    assert care == {"state": "verified_label", "instructions": "不可滚筒烘干"}


def test_unknown_category_has_no_temperature(sample_profile):
    document = sample_profile()
    document["analysis"]["category"] = "unknown"
    document["analysis"]["slot"] = "unknown"
    document["analysis"]["thickness"] = "unknown"
    document["analysis"]["thickness_evidence"]["confidence"] = 0
    derived = derive(Profile.model_validate(document))
    assert derived["temperature"]["min_c"] is None
    assert derived["temperature"]["source"] == "unknown"
    assert derived["seasons"] == []
    assert "category" in derived["review_flags"] and "thickness" in derived["review_flags"]


def test_low_confidence_and_unverified_labels_raise_flags(sample_profile):
    document = sample_profile()
    document["analysis"]["category_evidence"]["confidence"] = 0.5
    document["analysis"]["aesthetics"]["maturity"]["evidence"]["confidence"] = 0.3
    flags = derive(Profile.model_validate(document))["review_flags"]
    assert {"category", "maturity", "composition_unverified", "care_label_unverified"} <= set(flags)


def test_shorts_are_summer_only(sample_profile):
    document = sample_profile()
    document["analysis"].update(category="shorts", slot="bottom", thickness="heavy")
    bounds = derive(Profile.model_validate(document))["temperature"]
    assert (bounds["min_c"], bounds["max_c"]) == (18, 28)


def test_delicate_fibres_add_a_risk_note(sample_profile):
    document = sample_profile()
    document["analysis"]["material"]["fiber_guess"] = ["wool"]
    risks = derive(Profile.model_validate(document))["care_risks"]
    assert any("娇贵" in risk for risk in risks)


def test_structured_outerwear_gets_hanger_advice(sample_profile):
    document = sample_profile()
    document["analysis"]["material"]["construction"] = "woven"
    document["analysis"].update(category="blazer", slot="outerwear")
    advice = derive(Profile.model_validate(document))["storage_advice"]
    assert "衣架" in advice


def test_rules_refuse_a_range_for_an_unknown_category_even_if_the_model_would(sample_profile):
    """Defence in depth: the rule ignores slot and thickness when the category is unknown.

    The model now forbids this combination, so the profile is mutated after
    validation to prove the rule does not rely on that check.
    """
    profile = Profile.model_validate(sample_profile())
    profile.analysis.category = "unknown"  # bypasses validation on purpose
    derived = derive(profile)
    assert derived["temperature"]["min_c"] is None
    assert derived["temperature"]["source"] == "unknown"


def test_known_category_with_an_unknown_slot_has_no_range(sample_profile):
    document = sample_profile()
    document["analysis"]["slot"] = "unknown"  # established category, position not yet known
    derived = derive(Profile.model_validate(document))
    assert derived["temperature"]["min_c"] is None
