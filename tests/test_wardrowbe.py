"""Wardrowbe adapter (mocked HTTP) and the reviewed native projection."""

from uuid import uuid4

import httpx
import pytest

from wardrobe_intel.models import Profile
from wardrobe_intel.rules import derive
from wardrobe_intel.wardrowbe import (
    DuplicateNeedsReview,
    WardrowbeClient,
    native_payload,
)


def test_api_mock(tmp_path, photo):
    owner, item, key = str(uuid4()), str(uuid4()), "a" * 64
    path = photo(tmp_path / "main.jpg")

    def handler(request):
        if request.url.path == "/api/v1/users/me":
            return httpx.Response(200, json={"id": owner})
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={
                    "paths": {
                        "/api/v1/items/bulk": {
                            "post": {
                                "requestBody": {
                                    "content": {
                                        "multipart/form-data": {
                                            "schema": {
                                                "properties": {
                                                    "images": {},
                                                    "skip_ai": {},
                                                    "upload_keys": {},
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        },
                        "/api/v1/items/{item_id}": {"get": {}, "patch": {}},
                    }
                },
            )
        if request.url.path == "/api/v1/items/bulk":
            assert key.encode() in request.read()
            assert b'name="skip_ai"' in request.content and b'name="images"' in request.content
            return httpx.Response(
                201, json={"results": [{"success": True, "item": {"id": item, "user_id": owner}}]}
            )
        assert request.url.path == "/api/v1/items/" + item
        return httpx.Response(200, json={"id": item, "user_id": owner, "status": "ready"})

    client = WardrowbeClient("http://localhost:8000", "test", owner, httpx.MockTransport(handler))
    try:
        client.preflight()
        assert client.create(path, key) == item
        client.patch(item, {"name": "test"})
    finally:
        client.close()


def test_preflight_fails_closed(tmp_path, photo):
    owner = str(uuid4())
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/v1/users/me":
            return httpx.Response(200, json={"id": owner})
        return httpx.Response(200, json={"paths": {}})  # contract not discoverable

    client = WardrowbeClient("http://localhost:8000", "test", owner, httpx.MockTransport(handler))
    try:
        with pytest.raises(ValueError, match="bulk upload contract"):
            client.preflight()
        assert seen == ["/api/v1/users/me", "/openapi.json"]  # owner is still checked
        client.preflight(trust_api=True)
    finally:
        client.close()


def test_owner_mismatch_is_detected():
    def handler(request):
        return httpx.Response(200, json={"id": str(uuid4())})

    client = WardrowbeClient("http://localhost:8000", "t", uuid4(), httpx.MockTransport(handler))
    try:
        with pytest.raises(ValueError, match="does not match"):
            client.verify_owner()
    finally:
        client.close()


def test_duplicate_upload_needs_review(tmp_path, photo):
    def handler(request):
        return httpx.Response(
            200, json={"results": [{"success": False, "error_code": "duplicate"}]}
        )

    client = WardrowbeClient("http://localhost:8000", "t", uuid4(), httpx.MockTransport(handler))
    try:
        with pytest.raises(DuplicateNeedsReview):
            client.create(photo(tmp_path / "main.jpg"), "b" * 64)
        with pytest.raises(ValueError, match="stable upload key"):
            client.create(photo(tmp_path / "main.jpg"), "short")
    finally:
        client.close()


def test_client_validation():
    owner = uuid4()
    with pytest.raises(ValueError, match="authorized Wardrowbe token"):
        WardrowbeClient("http://localhost:8000", "", owner)
    with pytest.raises(ValueError, match="HTTPS or loopback"):
        WardrowbeClient("http://wardrobe.example.com", "t", owner)
    with pytest.raises(ValueError, match="invalid Wardrowbe URL"):
        WardrowbeClient("ftp://x", "t", owner)
    with pytest.raises(ValueError, match="badly formed"):
        WardrowbeClient("http://localhost:8000", "t", "not-a-uuid")


def test_native_payload_projection(sample_profile):
    profile = Profile.model_validate(sample_profile())
    payload = native_payload(profile, derive(profile))
    assert payload["name"] == "米白针织衫"
    assert payload["type"] == "sweater"
    assert payload["colors"] == ["beige"] and payload["primary_color"] == "beige"
    assert payload["tags"]["material"] == "knit"  # construction only: no fibre was verified
    assert payload["tags"]["style"] == ["old money"]
    assert "care_instructions" not in payload["tags"]  # never from an unverified label
    assert "brand" not in payload and "size" not in payload["tags"]


def test_native_payload_only_projects_verified_labels(sample_profile):
    document = sample_profile()
    analysis, review = document["analysis"], document["review"]
    analysis["care_label_text"] = "hand wash only"
    analysis["brand_label"], analysis["size_label"] = "Example", "M"
    analysis["material"]["composition_label_text"] = "100% wool"
    analysis["material"]["label_composition"] = [{"fiber": "wool", "percent": 100}]
    review.update(
        composition_verified=True,
        care_label_verified=True,
        care_instructions_confirmed="手洗",
        brand_size_verified=True,
        native_type="knitwear",
    )
    profile = Profile.model_validate(document)
    payload = native_payload(profile, derive(profile))
    assert payload["type"] == "knitwear"  # reviewer override wins over the mapping
    assert payload["brand"] == "Example" and payload["tags"]["size"] == "M"
    assert payload["tags"]["material"] == "wool 100%"
    assert payload["tags"]["care_instructions"] == "手洗"
