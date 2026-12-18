import json
from importlib.resources import files

from .models import Profile


def load_config(name):
    return json.loads(files("wardrobe_intel").joinpath(name).read_text(encoding="utf-8"))


def derive(profile: Profile) -> dict:
    a, r = profile.analysis, profile.review
    cfg = load_config("thermal_rules.json")
    thicknesses = ["very_light", "light", "medium", "heavy", "very_heavy"]
    bounds = None
    source = "unknown"
    if r.temp_min_c is not None:
        bounds = [r.temp_min_c, r.temp_max_c]
        source = "user"
    elif (
        # An unidentified garment has no defendable temperature range, even if a
        # slot and thickness were guessed: the heuristic keys off both, so both
        # must be established facts first.
        a.category != "unknown"
        and a.slot in cfg["slots"]
        and a.thickness in thicknesses
        and a.thickness_evidence.confidence >= 0.5
    ):
        bounds = cfg["slots"][a.slot][thicknesses.index(a.thickness)].copy()
        # Shorts expose legs; don't rely on thickness alone.
        if a.category == "shorts":
            bounds = [max(18, bounds[0]), max(28, bounds[1])]
        source = "heuristic"
    seasons = []
    if bounds:
        for s, (lo, hi) in cfg["season_bands"].items():
            if max(lo, bounds[0]) <= min(hi, bounds[1]):
                seasons.append(s)
    # Never convert an unverified photograph or fiber guess into a wash command.
    if r.care_label_verified and r.care_instructions_confirmed:
        care = {"state": "verified_label", "instructions": r.care_instructions_confirmed}
    else:
        care = {"state": "check_label", "instructions": None}
    risk = ["清洗前核对完整洗标、内衬、装饰和颜色；未知时不自动选择机洗、温度或烘干。"]
    storage = "清洁、干燥、通风处；实际收纳位置由用户指定。"
    if a.material.construction == "knit":
        storage = "建议折叠平放，避免长时间悬挂造成针织衣物变形。"
        risk.append("针织物可能拉伸、起球或毡缩；按洗标处理。")
    elif a.category in {"blazer", "coat", "trench", "suit"}:
        storage = "如版型适合，使用有支撑的衣架；重衣或易拉伸衣物需另行确认。"
    if r.composition_verified:
        known = {x.fiber for x in a.material.label_composition}
    else:
        known = set(a.material.fiber_guess)
    if known & {"wool", "cashmere", "silk", "leather", "down"}:
        risk.append("可能含娇贵面料或填充物，特别核对专用护理要求。")
    review_flags = []
    if a.category == "unknown" or a.category_evidence.confidence < 0.75:
        review_flags.append("category")
    if a.thickness == "unknown" or a.thickness_evidence.confidence < 0.65:
        review_flags.append("thickness")
    if not r.composition_verified:
        review_flags.append("composition_unverified")
    if not r.care_label_verified:
        review_flags.append("care_label_unverified")
    for k, v in a.aesthetics:
        if v.value is None or v.evidence.confidence < 0.65:
            review_flags.append(k)
    return {
        "rule_version": cfg["version"],
        "temperature": {
            "min_c": bounds[0] if bounds else None,
            "max_c": bounds[1] if bounds else None,
            "source": source,
            "context": cfg["description"],
        },
        "seasons": seasons,
        "care": care,
        "care_risks": risk,
        "storage_advice": storage,
        "review_flags": review_flags,
    }
