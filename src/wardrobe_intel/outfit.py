"""Illustrative next-phase ranking. Does not modify Wardrowbe outfits."""

import colorsys
from dataclasses import dataclass
from itertools import chain, islice, product

from .models import Profile
from .rules import derive


@dataclass(frozen=True)
class Garment:
    item_id: str
    profile: Profile
    available: bool = True


@dataclass(frozen=True)
class Request:
    maturity: float = 65
    visual_hardness: float = 45
    premium_look: float = 75
    style: str = "old_money"
    temperature_c: float | None = None


SLOT_WEIGHT = {
    "top": 1.0,
    "midlayer": 1.0,
    "outerwear": 1.3,
    "bottom": 1.0,
    "onepiece": 2.0,
    "shoes": 0.6,
    "accessory": 0.3,
}


def avg_pairs(pairs):
    return sum(v * w for v, w in pairs) / sum(w for _, w in pairs) if pairs else None


def axis_match(items, request):
    values = []
    for name in ("maturity", "visual_hardness", "premium_look"):
        target = getattr(request, name)
        data = []
        for g in items:
            a = g.profile.analysis
            axis = getattr(a.aesthetics, name)
            if axis.value is not None and axis.evidence.confidence >= 0.5:
                data.append((axis.value, SLOT_WEIGHT.get(a.slot, 1)))
        v = avg_pairs(data)
        if v is not None:
            values.append(max(0, 100 - abs(target - v)))
    return sum(values) / len(values) if values else None


def style_fit(items, style):
    vals = []
    for g in items:
        a = g.profile.analysis
        tag = next((t for t in a.styles if t.tag == style and t.evidence.confidence >= 0.5), None)
        # absent tag means unknown affinity, not zero.
        if tag:
            vals.append((tag.affinity, SLOT_WEIGHT.get(a.slot, 1)))
    return avg_pairs(vals)


def thermal_fit(items, t):
    if t is None:
        return None
    vals = []
    for g in items:
        a = g.profile.analysis
        if a.slot in {"shoes", "accessory"}:
            continue
        b = derive(g.profile)["temperature"]
        lo, hi = b["min_c"], b["max_c"]
        if lo is not None and hi is not None:
            dist = max(lo - t, t - hi, 0)
            # Soft penalty: ranges assume ordinary companion layers, not a physical model.
            vals.append(max(0, 100 - 12 * dist))
    return min(vals) if vals else None


def _hsv(h):
    return colorsys.rgb_to_hsv(*[int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)])


def color_fit(items):
    hs = []
    for g in items:
        colors = g.profile.analysis.colors
        if colors and colors[0].hex:
            hs.append(_hsv(colors[0].hex))
    if len(hs) < 2:
        return None
    vals = []
    for i, (h, s, v) in enumerate(hs):
        for h2, s2, v2 in hs[i + 1 :]:
            if min(s, s2) < 0.20 or min(v, v2) < 0.18:
                vals.append(90)
            else:
                d = min(abs(h - h2), 1 - abs(h - h2)) * 360
                vals.append(max(45, 100 - min(abs(d - x) for x in (0, 30, 120, 180)) * 0.7))
    return sum(vals) / len(vals)


def score(items, request):
    parts = {
        "aesthetic_target": axis_match(items, request),
        "style": style_fit(items, request.style),
        "temperature": thermal_fit(items, request.temperature_c),
        "color": color_fit(items),
    }
    weights = {"aesthetic_target": 35, "style": 25, "temperature": 25, "color": 15}
    expected = [k for k in parts if k != "temperature" or request.temperature_c is not None]
    valid = [(parts[k], weights[k]) for k in expected if parts[k] is not None]
    v = avg_pairs(valid)
    coverage = sum(w for _, w in valid) / sum(weights[k] for k in expected)
    # Also account for missing per-item evidence, so one tagged item cannot imply
    # full outfit certainty.
    possible = 0
    known = 0
    for g in items:
        a = g.profile.analysis
        for name in ("maturity", "visual_hardness", "premium_look"):
            possible += 1
            z = getattr(a.aesthetics, name)
            known += int(z.value is not None and z.evidence.confidence >= 0.5)
        possible += 2
        known += int(any(t.tag == request.style and t.evidence.confidence >= 0.5 for t in a.styles))
        known += int(bool(a.colors and a.colors[0].hex))
        if request.temperature_c is not None and a.slot not in {"shoes", "accessory"}:
            possible += 1
            known += int(derive(g.profile)["temperature"]["min_c"] is not None)
    evidence_coverage = known / possible if possible else 0
    return {
        "item_ids": [g.item_id for g in items],
        "parts": parts,
        "score": round(v, 2) if v is not None else None,
        "coverage": round(coverage * evidence_coverage, 3),
    }


def rank(garments, request, per_slot=6, max_candidates=1200, limit=10):
    if per_slot < 1 or max_candidates < 1 or limit < 1:
        raise ValueError("positive candidate limits required")
    if len({g.item_id for g in garments}) != len(garments):
        raise ValueError("duplicate garment IDs")
    slots = {}
    for g in garments:
        # Neither an unidentified garment nor an unidentified wearing position
        # may enter an outfit: it cannot be scored against a target without
        # inventing facts.
        if not g.available or g.profile.analysis.category == "unknown":
            continue
        if g.profile.analysis.slot == "unknown":
            continue
        slots.setdefault(g.profile.analysis.slot, []).append(g)

    def single(g):
        z = score([g], request)
        return ((z["score"] or 0) * (0.7 + 0.3 * z["coverage"]), g.item_id)

    for k in slots:
        slots[k] = sorted(slots[k], key=single, reverse=True)[:per_slot]
    tops = slots.get("top", []) + slots.get("midlayer", [])
    shoes = slots.get("shoes", [])
    outer = [None, *slots.get("outerwear", [])]
    bases = chain(
        product(tops, slots.get("bottom", []), shoes, outer),
        product(slots.get("onepiece", []), shoes, outer),
    )
    results = []
    # The per-slot cap bounds combinations; the global cap bounds evaluation.
    for candidate in islice(bases, max_candidates):
        g = [x for x in candidate if x is not None]
        if len({x.item_id for x in g}) != len(g):
            continue
        z = score(g, request)
        if z["score"] is not None:
            results.append(z)
    return sorted(
        results,
        key=lambda z: (z["score"] * (0.7 + 0.3 * z["coverage"]), z["coverage"], z["item_ids"]),
        reverse=True,
    )[:limit]
