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
        self, base_url, api_key, model, *, allow_remote=False, json_mode=False, transport=None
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
        return cls(
            base_url,
            os.getenv("AI_API_KEY", ""),
            model,
            allow_remote=os.getenv("ALLOW_REMOTE_VISION", "false").lower() == "true",
            json_mode=os.getenv("AI_JSON_MODE", "false").lower() == "true",
        )

    def analyze(self, photos: dict[str, Path]):
        prompt = files("wardrobe_intel").joinpath("vision_prompt.txt").read_text(encoding="utf-8")
        schema = json.dumps(Analysis.model_json_schema(), ensure_ascii=False)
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
                {"role": "system", "content": prompt + "\nJSON Schema:\n" + schema},
                {"role": "user", "content": content},
            ],
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        response = self.client.post("chat/completions", json=payload)
        response.raise_for_status()
        body = response.json()
        raw = body["choices"][0]["message"]["content"]
        self.last_usage = body.get("usage")
        if not isinstance(raw, str):
            raise ValueError("AI returned non-text content")
        # No unsafe eval, no arbitrary substring extraction.
        obj = json.loads(raw)
        return Analysis.model_validate(obj), raw

    def close(self):
        self.client.close()
