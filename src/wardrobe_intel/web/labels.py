"""Chinese display names for the codes kept in profiles, catalog rows and jobs.

The database stores stable English identifiers (``sweater``, ``old_money``,
``native_patch_pending``). They are keys, not copy: pages show these names and
fall back to the raw code with underscores turned into spaces when a code is
not listed, so a new value never breaks a page.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import get_args

from wardrobe_intel.models import CATEGORY_SLOTS, Category, Style

#: Offered in the wardrobe filters, in the order the model vocabulary uses.
CATEGORY_OPTIONS = [*CATEGORY_SLOTS, "other", "unknown"]
STYLE_OPTIONS = list(get_args(Style))
# CATEGORY_OPTIONS lists every category the model may return (nothing left out).
assert set(CATEGORY_OPTIONS) == set(get_args(Category))

#: Photo roles share codes with other vocabularies (``label`` is also an
#: evidence source), so they get their own names.
PHOTO_ROLES = {
    "main": "主图",
    "back": "背面",
    "detail": "纹理细节",
    "label": "成分标",
    "care": "洗标",
}

LABELS = {
    # category
    "tshirt": "T 恤",
    "polo": "Polo 衫",
    "shirt": "衬衫",
    "sweater": "针织衫",
    "cardigan": "开衫",
    "hoodie": "卫衣",
    "vest": "马甲",
    "blazer": "西装外套",
    "jacket": "夹克",
    "trench": "风衣",
    "coat": "大衣",
    "down_jacket": "羽绒服",
    "jeans": "牛仔裤",
    "trousers": "长裤",
    "shorts": "短裤",
    "skirt": "半裙",
    "dress": "连衣裙",
    "suit": "套装",
    "shoes": "鞋履",
    "bag": "包袋",
    "accessory": "配饰",
    "other": "其他",
    # wearing position
    "top": "上衣",
    "midlayer": "中层",
    "outerwear": "外套",
    "bottom": "下装",
    "onepiece": "连体",
    # thickness
    "very_light": "极薄",
    "light": "薄",
    "medium": "适中",
    "heavy": "厚",
    "very_heavy": "加厚",
    # style vocabulary
    "old_money": "老钱风",
    "quiet_luxury": "静奢",
    "minimalist": "极简",
    "preppy": "学院风",
    "business": "商务",
    "smart_casual": "商务休闲",
    "streetwear": "街头",
    "workwear": "工装",
    "outdoor": "户外",
    "athleisure": "运动休闲",
    "vintage": "复古",
    "romantic": "浪漫",
    "cute": "甜美",
    "gorpcore": "山系",
    "formal": "正式",
    "casual": "日常",
    # material
    "knit": "针织",
    "woven": "梭织",
    "denim": "丹宁",
    "leather_like": "皮革感",
    "fleece": "摇粒绒",
    "cotton": "棉",
    "wool": "羊毛",
    "cashmere": "羊绒",
    "silk": "真丝",
    "linen": "亚麻",
    "polyester": "涤纶",
    "nylon": "锦纶",
    "viscose": "粘纤",
    "lyocell": "莱赛尔",
    "acrylic": "腈纶",
    "elastane": "氨纶",
    "leather": "皮革",
    "down": "羽绒",
    # aesthetic axes
    "maturity": "成熟度",
    "visual_hardness": "硬朗度",
    "premium_look": "贵气感",
    "formality": "正式度",
    "physical_stiffness": "挺括度",
    # evidence source and confidence wording
    "visual": "看图判断",
    "label": "标签原文",
    "user": "人工确认",
    # item phases
    "staged": "待分析",
    "draft": "待审核",
    "approved": "待入库",
    "uploading": "入库中",
    "uploaded": "入库中",
    "profile_saved": "入库中",
    "native_patch_pending": "待对账",
    "synced": "已入库",
    # queue
    "analyze": "首次分析",
    "reanalyze": "重新分析",
    "pending": "排队中",
    "running": "分析中",
    "done": "已完成",
    "failed": "失败",
    # derived values
    "heuristic": "按穿搭位与厚度推算",
    "verified_label": "已核对洗标",
    "check_label": "洗标待核对",
    "spring": "春",
    "summer": "夏",
    "autumn": "秋",
    "winter": "冬",
    "unknown": "未知",
    # review flags
    "category": "品类待确认",
    "thickness": "厚度待确认",
    "composition_unverified": "成分未核对",
    "care_label_unverified": "洗标未核对",
}

#: Job states that mean "nothing is running for this item any more".
PHASE_TONE = {
    "staged": "neutral",
    "draft": "accent",
    "approved": "warn",
    "uploading": "warn",
    "uploaded": "warn",
    "profile_saved": "warn",
    "native_patch_pending": "warn",
    "synced": "ok",
}
JOB_TONE = {"pending": "neutral", "running": "accent", "done": "ok", "failed": "bad"}


def zh(code) -> str:
    """Display name for a stored code; unlisted codes stay readable."""
    if code is None or code == "":
        return "—"
    text = str(code)
    return LABELS.get(text, text.replace("_", " "))


def tone(code, table: dict[str, str]) -> str:
    """Colour family of a phase/job code (used for tags)."""
    return table.get(str(code), "neutral")


def photo_role(name) -> str:
    """``care.jpg`` / ``care`` → ``洗标``."""
    if not name:
        return "—"
    return PHOTO_ROLES.get(str(name).removesuffix(".jpg"), zh(name))


def style_names(styles: Iterable[dict] | None, limit: int = 3) -> list[str]:
    """Style names ordered by the model's own affinity, strongest first."""
    if not styles:
        return []
    ranked = sorted(styles, key=lambda tag: tag.get("affinity", 0), reverse=True)
    return [zh(tag.get("tag")) for tag in ranked[:limit]]


def phase_label(state: dict, has_draft: bool = False, has_next: bool = False) -> str:
    """What the reviewer should do next, in one short phrase."""
    if has_next:
        return "新版本待审"
    phase = state.get("phase")
    if phase == "staged":
        return "待审核" if has_draft else "待分析"
    return zh(phase)


def percent(value) -> str:
    """``0.85`` → ``85%``; missing values stay a dash."""
    if value is None:
        return "—"
    return f"{round(float(value) * 100)}%"


def temp_range(low, high) -> str:
    if low is None and high is None:
        return "—"
    return f"{'' if low is None else _trim(low)}–{'' if high is None else _trim(high)}°C"


def _trim(value) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"
