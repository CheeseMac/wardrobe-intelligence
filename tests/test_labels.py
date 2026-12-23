"""Display names: the interface never shows a raw English code."""

from wardrobe_intel.web.labels import (
    CATEGORY_OPTIONS,
    STYLE_OPTIONS,
    percent,
    phase_label,
    photo_role,
    style_names,
    temp_range,
    zh,
)


def test_codes_get_chinese_names_and_unknown_codes_stay_readable():
    assert zh("sweater") == "针织衫"
    assert zh("old_money") == "老钱风"
    assert zh("native_patch_pending") == "待对账"
    assert zh("a_code_added_later") == "a code added later"
    assert zh(None) == "—"


def test_every_category_and_style_option_is_named():
    for code in [*CATEGORY_OPTIONS, *STYLE_OPTIONS]:
        assert zh(code) != code, code
    assert zh("unknown") != "unknown"


def test_photo_roles_have_their_own_names():
    assert photo_role("care.jpg") == "洗标"
    assert photo_role("label") == "成分标"  # not the evidence-source meaning
    assert photo_role("main.jpg") == "主图"
    assert photo_role("") == "—"


def test_phase_label_says_what_to_do_next():
    assert phase_label({"phase": "staged"}) == "待分析"
    assert phase_label({"phase": "staged"}, has_draft=True) == "待审核"
    assert phase_label({"phase": "approved"}) == "待入库"
    assert phase_label({"phase": "synced"}) == "已入库"
    assert phase_label({"phase": "synced"}, has_next=True) == "新版本待审"


def test_style_names_follow_the_models_affinity():
    styles = [{"tag": "preppy", "affinity": 50}, {"tag": "old_money", "affinity": 92}]
    assert style_names(styles) == ["老钱风", "学院风"]
    assert style_names(styles, limit=1) == ["老钱风"]
    assert style_names([]) == []
    assert style_names(None) == []


def test_percent_and_temperature_formatting():
    assert percent(0.85) == "85%"
    assert percent(None) == "—"
    assert temp_range(12, 22) == "12–22°C"
    assert temp_range(18, 28.5) == "18–28.5°C"
    assert temp_range(None, None) == "—"
