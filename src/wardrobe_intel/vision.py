import base64
import json
import os
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .models import Analysis


def _local(host):
    return host in {"localhost", "127.0.0.1", "::1"}


class VisionClient:
    def __init__(
        self,
        base_url,
        api_key,
        model,
        *,
        allow_remote=False,
        json_mode=False,
        max_tokens=None,
        transport=None,
    ):
        host = urlparse(base_url).hostname
        if not host or urlparse(base_url).scheme not in {"http", "https"}:
            raise ValueError("invalid AI_BASE_URL")
        if not _local(host) and not allow_remote:
            raise ValueError(
                "remote vision blocked; set ALLOW_REMOTE_VISION=true only with consent"
            )
        if not _local(host) and urlparse(base_url).scheme != "https":
            raise ValueError("remote AI endpoint must use HTTPS (or use a local tunnel)")
        self.model, self.json_mode = model, json_mode
        #: Output cap, sent only when set. Leave it unset unless a provider
        #: needs one: a reasoning model counts its thinking against the cap and
        #: then returns an empty or cut-off answer.
        self.max_tokens = max_tokens
        #: ``usage`` object of the last response (tokens and, if the provider
        #: reports one, cost); ``None`` when the provider sends none.
        self.last_usage: dict | None = None
        self.client = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            timeout=120,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            transport=transport,
            follow_redirects=False,
        )

    @classmethod
    def from_env(cls):
        base_url = os.environ.get("AI_BASE_URL", "").strip()
        model = os.environ.get("AI_VISION_MODEL", "").strip()
        if not base_url or not model:
            raise ValueError(
                "视觉模型未配置：需要环境变量 AI_BASE_URL 与 AI_VISION_MODEL"
                "（密钥放 AI_API_KEY；远程服务还需 ALLOW_REMOTE_VISION=true）"
            )
        cap = os.environ.get("AI_MAX_TOKENS", "").strip()
        if cap and (not cap.isdigit() or int(cap) <= 0):
            raise ValueError("AI_MAX_TOKENS 必须是正整数（或不设置，用模型默认值）")
        return cls(
            base_url,
            os.getenv("AI_API_KEY", ""),
            model,
            allow_remote=os.getenv("ALLOW_REMOTE_VISION", "false").lower() == "true",
            json_mode=os.getenv("AI_JSON_MODE", "false").lower() == "true",
            max_tokens=int(cap) if cap else None,
        )

    def analyze(self, photos: dict[str, Path]):
        prompt = files("wardrobe_intel").joinpath("vision_prompt.txt").read_text(encoding="utf-8")
        schema = _analysis_schema()
        content = [{"type": "text", "text": "以下图片属于一件衣服。返回符合 schema 的 JSON。"}]
        for role, p in photos.items():
            encoded = base64.b64encode(p.read_bytes()).decode("ascii")
            content.extend(
                [
                    {"type": "text", "text": f"照片角色: {role}"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + encoded},
                    },
                ]
            )
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": prompt + "\nJSON Schema:\n" + json.dumps(schema, ensure_ascii=False),
                },
                {"role": "user", "content": content},
            ],
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        response = self.client.post("chat/completions", json=payload)
        response.raise_for_status()
        body = response.json()
        choice = body["choices"][0]
        raw = choice["message"]["content"]
        self.last_usage = body.get("usage")
        if not isinstance(raw, str):
            raise ValueError("AI returned non-text content")
        if not raw.strip():
            # Reasoning models spend the output budget on hidden thinking first.
            reason = choice.get("finish_reason")
            hint = "输出被 max_tokens 截断" if reason == "length" else "没有返回正文"
            raise ValueError(
                f"AI {hint}（finish_reason={reason}）。思考型模型会先消耗输出额度，"
                "不要设置过小的 AI_MAX_TOKENS"
            )
        answer = _prune_to_schema(_load_json(raw), schema, schema.get("$defs", {}))
        return Analysis.model_validate(answer), raw

    def close(self):
        self.client.close()


_ANALYSIS_SCHEMA: dict | None = None


def _analysis_schema() -> dict:
    global _ANALYSIS_SCHEMA
    if _ANALYSIS_SCHEMA is None:
        _ANALYSIS_SCHEMA = Analysis.model_json_schema()
    return _ANALYSIS_SCHEMA


def _prune_to_schema(value, schema: dict, defs: dict):
    """Drop fields the schema does not declare; leave declared values untouched.

    A model sometimes adds harmless extra keys (``"category_evidence_note": null``)
    that ``extra="forbid"`` would reject although every declared field is fine.
    Types, enums, ranges and required fields are not relaxed here: Pydantic still
    validates them exactly as before.
    """
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _prune_to_schema(value, defs[name], defs)
    if "anyOf" in schema:
        options = [option for option in schema["anyOf"] if option.get("type") != "null"]
        if value is None or len(options) != 1:
            return value  # Optional null, or a real union left to Pydantic
        return _prune_to_schema(value, options[0], defs)
    if isinstance(value, dict) and schema.get("properties"):
        properties = schema["properties"]
        return {
            key: _prune_to_schema(item, properties[key], defs)
            for key, item in value.items()
            if key in properties
        }
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [_prune_to_schema(item, schema["items"], defs) for item in value]
    return value


def _load_json(raw: str) -> dict:
    """Parse the answer, tolerating only an enclosing Markdown code fence.

    No eval and no hunting for a JSON fragment inside prose: a model that
    writes text around the object is reported, not guessed at.
    """
    text = raw.strip()
    if text.startswith("```"):
        text = text[3:]
        if "\n" in text:
            text = text.split("\n", 1)[1]
        elif text[:4].lower() == "json":
            text = text[4:]
        text = text.rsplit("```", 1)[0]
    text = text.strip()
    try:
        obj = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"AI 返回的不是合法 JSON（{exc.msg}）；开头：{text[:60]!r}") from exc
    if not isinstance(obj, dict):
        raise ValueError("AI 返回的 JSON 不是对象")
    return obj
