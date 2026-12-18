"""Outfit ranking prototype on synthetic garments."""

import pytest

from wardrobe_intel.models import Profile
from wardrobe_intel.outfit import Garment, Request, color_fit, rank, score


def garments(sample_wardrobe):
    return [Garment(str(i), Profile.model_validate(doc)) for i, doc in enumerate(sample_wardrobe)]


def test_rank_distinct_and_availability(sample_wardrobe):
    items = [
        Garment(str(i), Profile.model_validate(x), available=(i != 1))
        for i, x in enumerate(sample_wardrobe)
    ]
    ranked = rank(items, Request(temperature_c=18))
    assert ranked and all("1" not in outfit["item_ids"] for outfit in ranked)
    assert all(len(outfit["item_ids"]) == len(set(outfit["item_ids"])) for outfit in ranked)
    assert all(0 <= outfit["score"] <= 100 and 0 <= outfit["coverage"] <= 1 for outfit in ranked)


def test_results_are_sorted_and_limited(sample_wardrobe):
    ranked = rank(garments(sample_wardrobe), Request(temperature_c=18), limit=3)
    assert len(ranked) == 3
    keys = [outfit["score"] * (0.7 + 0.3 * outfit["coverage"]) for outfit in ranked]
    assert keys == sorted(keys, reverse=True)


def test_temperature_weight_drops_without_a_temperature(sample_wardrobe):
    items = garments(sample_wardrobe)
    with_temp = score(items[:3], Request(temperature_c=18))
    without = score(items[:3], Request())
    assert with_temp["parts"]["temperature"] is not None
    assert without["parts"]["temperature"] is None  # not filled with 0, its weight is removed
    assert set(without["parts"]) == set(with_temp["parts"])


def test_out_of_range_temperature_is_penalised(sample_wardrobe):
    sweater = [Garment("0", Profile.model_validate(sample_wardrobe[0]))]  # 10..22 °C
    assert score(sweater, Request(temperature_c=18))["parts"]["temperature"] == 100
    assert (
        score(sweater, Request(temperature_c=30))["parts"]["temperature"] == 4
    )  # 8 °C over, 12/°C
    assert score(sweater, Request(temperature_c=-30))["parts"]["temperature"] == 0  # floor


def test_color_fit_handles_neutrals_and_unknown_hex(sample_wardrobe):
    docs = [Profile.model_validate(doc) for doc in sample_wardrobe]
    beige, navy = Garment("a", docs[0]), Garment("b", docs[1])
    assert color_fit([beige, navy]) == 90  # a neutral colour relaxes the rule
    uncaptured = {**sample_wardrobe[0]}
    uncaptured["analysis"] = {**uncaptured["analysis"], "colors": []}
    assert color_fit([Garment("c", Profile.model_validate(uncaptured)), navy]) is None


def test_invalid_limits_and_duplicates(sample_wardrobe):
    items = garments(sample_wardrobe)
    with pytest.raises(ValueError, match="positive"):
        rank(items, Request(), per_slot=0)
    with pytest.raises(ValueError, match="duplicate"):
        rank(items + items[:1], Request())
    assert rank([], Request()) == []


def test_single_item_outfits_score_neutral_axes(sample_wardrobe):
    """A target equal to the garment's own coordinates scores 100 on the axis part."""
    profile = Profile.model_validate(sample_wardrobe[0])
    axis = profile.analysis.aesthetics
    request = Request(
        maturity=axis.maturity.value,
        visual_hardness=axis.visual_hardness.value,
        premium_look=axis.premium_look.value,
    )
    assert score([Garment("0", profile)], request)["parts"]["aesthetic_target"] == 100


def test_unidentified_garments_never_enter_an_outfit(sample_wardrobe):
    identified = Profile.model_validate(sample_wardrobe[0])
    mystery = Profile.model_validate(
        {
            **sample_wardrobe[0],
            "analysis": {
                **sample_wardrobe[0]["analysis"],
                "category": "unknown",
                "slot": "unknown",
            },
        }
    )
    garments = [Garment("mystery", mystery), Garment("0", identified)]
    ranked = rank(garments, Request(temperature_c=18))
    assert all("mystery" not in outfit["item_ids"] for outfit in ranked)
