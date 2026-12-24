"""Vision client: request shape, strict JSON handling and the remote-consent guard."""

import base64
import json

import httpx
import pytest

from wardrobe_intel.vision import VisionClient


def mock_transport(handler):
    return httpx.MockTransport(handler)


def test_mock_vision(tmp_path, photo, sample_profile):
    path = photo(tmp_path / "main.jpg")

    def handler(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test"
        system = body["messages"][0]["content"]
        assert "maturity" in system and "JSON Schema" in system  # prompt + schema
        content = body["messages"][1]["content"]
        assert content[-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert (
            base64.b64decode(content[-1]["image_url"]["url"].split(",", 1)[1]) == path.read_bytes()
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(sample_profile()["analysis"])}}]},
        )

    client = VisionClient(
        "http://localhost:11434/v1", "test", "mock", transport=mock_transport(handler)
    )
    try:
        analysis, raw = client.analyze({"main": path})
        assert analysis.category == "sweater"
        assert json.loads(raw)["name"] == "米白针织衫"
    finally:
        client.close()


def test_json_mode_is_opt_in(tmp_path, photo, sample_profile):
    seen = []

    def handler(request):
        seen.append("response_format" in json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(sample_profile()["analysis"])}}]},
        )

    for json_mode in (False, True):
        client = VisionClient(
            "http://localhost:11434/v1",
            "",
            "mock",
            json_mode=json_mode,
            transport=mock_transport(handler),
        )
        client.analyze({"main": photo(tmp_path / "main.jpg")})
        client.close()
    assert seen == [False, True]


@pytest.mark.parametrize(
    "content",
    [
        "Sure! Here is the JSON: {...}",
        "```json\n{}\n```",
        {"not": "text"},
    ],
)
def test_non_json_output_is_an_error(tmp_path, photo, content):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = VisionClient(
        "http://localhost:11434/v1", "", "mock", transport=mock_transport(handler)
    )
    with pytest.raises(ValueError):  # nothing is salvaged from free text
        client.analyze({"main": photo(tmp_path / "main.jpg")})
    client.close()


def test_extra_fields_invented_by_the_model_are_dropped(tmp_path, photo, sample_profile):
    # The real gateway run returned these two null "note" keys and nothing else wrong.
    analysis = sample_profile()["analysis"]
    analysis["category_evidence_note"] = None
    analysis["aesthetics_evidence"] = None
    analysis["aesthetics"]["maturity"]["note"] = None  # nested stray key
    analysis["colors"][0]["note"] = "stray"

    def handler(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(analysis)}}]}
        )

    client = VisionClient(
        "http://localhost:11434/v1", "", "mock", transport=mock_transport(handler)
    )
    try:
        parsed, _raw = client.analyze({"main": photo(tmp_path / "main.jpg")})
        assert parsed.category == "sweater"
        assert parsed.aesthetics.maturity.value == 63  # declared fields untouched
        assert parsed.colors[0].name  # colours survive pruning
    finally:
        client.close()


def test_schema_violations_are_rejected(tmp_path, photo, sample_profile):
    analysis = sample_profile()["analysis"]
    analysis["aesthetics"]["maturity"]["value"] = 500

    def handler(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(analysis)}}]}
        )

    client = VisionClient(
        "http://localhost:11434/v1", "", "mock", transport=mock_transport(handler)
    )
    with pytest.raises(ValueError):
        client.analyze({"main": photo(tmp_path / "main.jpg")})
    client.close()


def test_remote_endpoint_needs_consent_and_https():
    with pytest.raises(ValueError, match="remote vision blocked"):
        VisionClient("https://example.com/v1", "test", "mock")
    with pytest.raises(ValueError, match="HTTPS"):
        VisionClient("http://example.com/v1", "test", "mock", allow_remote=True)
    with pytest.raises(ValueError, match="invalid AI_BASE_URL"):
        VisionClient("ftp://example.com/v1", "test", "mock", allow_remote=True)
    VisionClient("https://example.com/v1", "test", "mock", allow_remote=True).close()
    VisionClient("http://127.0.0.1:11434/v1", "", "mock").close()  # loopback needs no consent


def test_from_env(monkeypatch, sample_profile):
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("AI_VISION_MODEL", "mock")
    client = VisionClient.from_env()
    assert (client.model, client.json_mode) == ("mock", False)
    client.close()
    monkeypatch.delenv("AI_BASE_URL")
    with pytest.raises(ValueError, match="视觉模型未配置"):
        VisionClient.from_env()
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.delenv("AI_VISION_MODEL")
    with pytest.raises(ValueError, match="AI_VISION_MODEL"):
        VisionClient.from_env()


def test_a_markdown_fence_around_the_object_is_tolerated(tmp_path, photo, sample_profile):
    analysis = json.dumps(sample_profile()["analysis"])

    def handler(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": f"```json\n{analysis}\n```"}}]}
        )

    client = VisionClient(
        "http://localhost:11434/v1", "", "mock", transport=mock_transport(handler)
    )
    try:
        parsed, raw = client.analyze({"main": photo(tmp_path / "main.jpg")})
        assert parsed.category == "sweater" and raw.startswith("```")  # raw is kept as received
    finally:
        client.close()


@pytest.mark.parametrize(
    "content, reason, expected",
    [
        ("", "length", "max_tokens"),
        ("   ", "stop", "没有返回正文"),
        ("好的，这是结果：{", "stop", "不是合法 JSON"),
        ('["not", "an", "object"]', "stop", "不是对象"),
    ],
)
def test_unusable_answers_say_why(tmp_path, photo, content, reason, expected):
    def handler(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}, "finish_reason": reason}]}
        )

    client = VisionClient(
        "http://localhost:11434/v1", "", "mock", transport=mock_transport(handler)
    )
    with pytest.raises(ValueError, match=expected):
        client.analyze({"main": photo(tmp_path / "main.jpg")})
    client.close()


def test_max_tokens_is_sent_only_when_configured(monkeypatch, tmp_path, photo, sample_profile):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content).get("max_tokens"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(sample_profile()["analysis"])}}]},
        )

    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("AI_VISION_MODEL", "mock")
    monkeypatch.delenv("AI_MAX_TOKENS", raising=False)
    for value in (None, "8192"):
        if value:
            monkeypatch.setenv("AI_MAX_TOKENS", value)
        configured = VisionClient.from_env()
        configured.close()
        client = VisionClient(
            "http://localhost:11434/v1",
            "",
            "mock",
            max_tokens=configured.max_tokens,
            transport=mock_transport(handler),
        )
        client.analyze({"main": photo(tmp_path / "main.jpg")})
        client.close()
    assert seen == [None, 8192]  # unset by default: reasoning models need the model's own limit
    monkeypatch.setenv("AI_MAX_TOKENS", "0")
    with pytest.raises(ValueError, match="AI_MAX_TOKENS"):
        VisionClient.from_env()
