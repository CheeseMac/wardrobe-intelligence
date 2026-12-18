from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Category = Literal[
    "tshirt",
    "polo",
    "shirt",
    "sweater",
    "cardigan",
    "hoodie",
    "vest",
    "blazer",
    "jacket",
    "trench",
    "coat",
    "down_jacket",
    "jeans",
    "trousers",
    "shorts",
    "skirt",
    "dress",
    "suit",
    "shoes",
    "bag",
    "accessory",
    "other",
    "unknown",
]
Slot = Literal[
    "top", "midlayer", "outerwear", "bottom", "onepiece", "shoes", "accessory", "unknown"
]
Thickness = Literal["very_light", "light", "medium", "heavy", "very_heavy", "unknown"]
Fiber = Literal[
    "cotton",
    "wool",
    "cashmere",
    "silk",
    "linen",
    "polyester",
    "nylon",
    "viscose",
    "lyocell",
    "acrylic",
    "elastane",
    "leather",
    "down",
    "other",
    "unknown",
]
Style = Literal[
    "old_money",
    "quiet_luxury",
    "minimalist",
    "preppy",
    "business",
    "smart_casual",
    "streetwear",
    "workwear",
    "outdoor",
    "athleisure",
    "vintage",
    "romantic",
    "cute",
    "gorpcore",
    "formal",
    "casual",
    "other",
]


class Evidence(StrictModel):
    source: Literal["visual", "label", "user", "unknown"]
    confidence: float = Field(ge=0, le=1)
    detail: str = Field(max_length=500)
    photo_role: Literal["main", "back", "detail", "label", "care"] | None = None


class Axis(StrictModel):
    value: int | None = Field(ge=0, le=100)
    evidence: Evidence

    @model_validator(mode="after")
    def check_unknown(self):
        if self.value is None and self.evidence.confidence != 0:
            raise ValueError("unknown axis must have confidence 0")
        return self


class Aesthetics(StrictModel):
    maturity: Axis  # 0 youthful, 100 mature
    visual_hardness: Axis  # 0 soft-looking, 100 structured/hard-looking
    premium_look: Axis  # 0 casual/basic-looking, 100 refined/luxurious-looking
    formality: Axis
    physical_stiffness: Axis  # separate from visual hardness, unknown if not observable


class FiberPercent(StrictModel):
    fiber: Fiber
    percent: float = Field(gt=0, le=100)


class Material(StrictModel):
    construction: Literal["knit", "woven", "denim", "leather_like", "fleece", "other", "unknown"]
    fiber_guess: list[Fiber] = Field(default_factory=list, max_length=5)
    guess_evidence: Evidence
    # A single composition for the main shell, not combined lining/shell.
    # Values are provisional transcription until reviewer checks label.
    label_composition: list[FiberPercent] = Field(default_factory=list, max_length=10)
    composition_label_text: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def check_composition(self):
        if self.label_composition:
            if not self.composition_label_text:
                raise ValueError("percentages require actual label transcription")
            total = sum(x.percent for x in self.label_composition)
            if not 99 <= total <= 101:
                raise ValueError("complete main-shell percentages must total approximately 100")
            if len({x.fiber for x in self.label_composition}) != len(self.label_composition):
                raise ValueError("duplicate fibers")
        return self


class Color(StrictModel):
    name: str = Field(min_length=1, max_length=40)
    hex: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")


class StyleTag(StrictModel):
    tag: Style
    affinity: int = Field(ge=0, le=100)
    evidence: Evidence


class Analysis(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    category: Category
    category_evidence: Evidence
    slot: Slot
    colors: list[Color] = Field(default_factory=list, max_length=5)
    pattern: str | None = Field(default=None, max_length=80)
    fit: str | None = Field(default=None, max_length=80)
    silhouette: str | None = Field(default=None, max_length=120)
    thickness: Thickness
    thickness_evidence: Evidence
    lining: Literal["yes", "no", "unknown"]
    material: Material
    brand_label: str | None = Field(default=None, max_length=100)
    size_label: str | None = Field(default=None, max_length=32)
    care_label_text: str | None = Field(default=None, max_length=1000)
    aesthetics: Aesthetics
    styles: list[StyleTag] = Field(default_factory=list, max_length=8)
    occasions: list[str] = Field(default_factory=list, max_length=8)
    observations: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def unique_tags(self):
        if len({x.tag for x in self.styles}) != len(self.styles):
            raise ValueError("duplicate style tags")
        return self


class Review(StrictModel):
    # These are reviewer-only switches. Never populated by the model.
    composition_verified: bool = False
    care_label_verified: bool = False
    brand_size_verified: bool = False
    care_instructions_confirmed: str | None = Field(default=None, max_length=255)
    storage_location: str | None = Field(default=None, max_length=100)
    purchase_price: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    native_type: str | None = Field(default=None, min_length=1, max_length=50)
    notes: str | None = Field(default=None, max_length=1000)
    temp_min_c: float | None = Field(default=None, ge=-40, le=55)
    temp_max_c: float | None = Field(default=None, ge=-40, le=55)

    @model_validator(mode="after")
    def validate_manual(self):
        if (self.temp_min_c is None) != (self.temp_max_c is None):
            raise ValueError("set both temperature bounds or neither")
        if self.temp_min_c is not None and self.temp_min_c > self.temp_max_c:
            raise ValueError("inverted temperature range")
        if (self.purchase_price is None) != (self.currency is None):
            raise ValueError("price and currency must be supplied together")
        return self


class Profile(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    analysis: Analysis
    review: Review = Field(default_factory=Review)

    @model_validator(mode="after")
    def check_verified(self):
        if self.review.composition_verified and not self.analysis.material.composition_label_text:
            raise ValueError("composition verification requires label text")
        if self.review.care_label_verified and not self.analysis.care_label_text:
            raise ValueError("care verification requires label text")
        if self.review.care_instructions_confirmed and not self.review.care_label_verified:
            raise ValueError("confirmed laundering instructions require verified label")
        return self
