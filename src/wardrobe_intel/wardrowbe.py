import os
from urllib.parse import urlparse
from uuid import UUID

import httpx

from .rules import load_config

PREFIX = "/api/v1"


class DuplicateNeedsReview(RuntimeError):
    pass


class WardrowbeClient:
    def __init__(self, url, token, owner, transport=None):
        self.owner = str(UUID(str(owner)))
        u = urlparse(url)
        if not u.hostname or u.scheme not in {"http", "https"}:
            raise ValueError("invalid Wardrowbe URL")
        if u.scheme == "http" and u.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("use HTTPS or loopback tunnel for Wardrowbe")
        if not token:
            raise ValueError("missing authorized Wardrowbe token")
        self.client = httpx.Client(
            base_url=url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=90,
            transport=transport,
            follow_redirects=False,
        )

    @classmethod
    def from_env(cls):
        return cls(
            os.environ["WARDROWBE_BASE_URL"],
            os.environ["WARDROWBE_TOKEN"],
            os.environ["WARDROWBE_USER_ID"],
        )

    def json(self, method, path, **kw):
        r = self.client.request(method, path, **kw)
        r.raise_for_status()
        return r.json()

    def verify_owner(self):
        user = self.json("GET", PREFIX + "/users/me")
        if str(user.get("id")) != self.owner:
            raise ValueError("token owner does not match WARDROWBE_USER_ID")

    def preflight(self, trust_api=False):
        self.verify_owner()
        if trust_api:
            return  # explicit override only for manually checked private deployment
        spec = self.json("GET", "/openapi.json")
        # A missing path is as unusable as a wrong one: fail closed with one message.
        try:
            bulk = spec["paths"][PREFIX + "/items/bulk"]["post"]
            schema = bulk["requestBody"]["content"]["multipart/form-data"]["schema"]
            if "$ref" in schema:
                schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
            item = spec["paths"][PREFIX + "/items/{item_id}"]
            properties = set(schema.get("properties", {}))
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(
                "installed Wardrowbe lacks expected idempotent bulk upload contract"
            ) from e
        if not {"images", "upload_keys", "skip_ai"} <= properties:
            raise ValueError("installed Wardrowbe lacks expected idempotent bulk upload contract")
        if not isinstance(item, dict) or not {"get", "patch"} <= set(item):
            raise ValueError("installed Wardrowbe lacks expected GET/PATCH contract")

    def get(self, item_id):
        item = self.json("GET", PREFIX + "/items/" + str(UUID(str(item_id))))
        if str(item.get("id")) != str(item_id) or str(item.get("user_id")) != self.owner:
            raise ValueError("item owner/id mismatch")
        return item

    def create(self, main, key):
        if len(key) != 64:
            raise ValueError("invalid stable upload key")
        # A one-image request to the native bulk API deliberately uses the upstream
        # per-file key. The CLI processes arbitrarily large batches sequentially.
        with main.open("rb") as f:
            res = self.json(
                "POST",
                PREFIX + "/items/bulk",
                data={"skip_ai": "true", "upload_keys": key},
                files=[("images", ("main.jpg", f, "image/jpeg"))],
            )
        results = res.get("results", [])
        if len(results) != 1:
            raise RuntimeError("unexpected bulk response; retry with SAME key")
        row = results[0]
        if not row.get("success"):
            if row.get("error_code") in {"duplicate", "DUPLICATE_ITEM"}:
                raise DuplicateNeedsReview(
                    "possible existing item: inspect in Wardrowbe and link explicitly"
                )
            raise RuntimeError("native upload failed: " + str(row.get("error_code", "unknown")))
        item = row.get("item")
        if not item or str(item.get("user_id")) != self.owner:
            raise ValueError("missing item/owner in upload response")
        return str(UUID(str(item["id"])))

    def patch(self, item_id, payload):
        self.get(item_id)
        result = self.json("PATCH", PREFIX + "/items/" + item_id, json=payload)
        if str(result.get("id")) != item_id or str(result.get("user_id")) != self.owner:
            raise RuntimeError("unexpected PATCH response; inspect item")
        return result

    def close(self):
        self.client.close()


def native_payload(profile, derived):
    a, r = profile.analysis, profile.review
    m = load_config("native_mapping.json")
    p = {"name": a.name}
    # These type candidates are intentionally editable and require a smoke test
    # against the deployed wardrobe vocabulary.
    if r.native_type:
        p["type"] = r.native_type
    elif a.category_evidence.confidence >= 0.75 and a.category in m["type_candidates"]:
        p["type"] = m["type_candidates"][a.category]
    allowed = set(m["color_candidates"])
    colors = list(dict.fromkeys(c.name.lower() for c in a.colors if c.name.lower() in allowed))
    if colors:
        p["colors"] = colors
        p["primary_color"] = colors[0]
    tags = {}
    if a.pattern:
        tags["pattern"] = a.pattern
    if a.fit:
        tags["fit"] = a.fit
    if r.composition_verified and a.material.label_composition:
        tags["material"] = ", ".join(
            f"{x.fiber} {x.percent:g}%" for x in a.material.label_composition
        )
    elif a.material.construction != "unknown":
        # Report construction, not invented fiber content.
        tags["material"] = a.material.construction
    styles = [
        t.tag.replace("_", " ")
        for t in a.styles
        if t.affinity >= m["style_min_affinity"] and t.evidence.confidence >= 0.65
    ]
    if styles:
        tags["style"] = styles
    if derived["seasons"]:
        tags["season"] = derived["seasons"]
    if (
        a.aesthetics.formality.value is not None
        and a.aesthetics.formality.evidence.confidence >= 0.65
    ):
        v = a.aesthetics.formality.value
        tags["formality"] = "casual" if v < 40 else "smart casual" if v < 70 else "formal"
    if r.care_label_verified and r.care_instructions_confirmed:
        tags["care_instructions"] = r.care_instructions_confirmed
    if r.brand_size_verified:
        if a.brand_label:
            p["brand"] = a.brand_label
        if a.size_label:
            tags["size"] = a.size_label
    if tags:
        p["tags"] = tags
    return p
