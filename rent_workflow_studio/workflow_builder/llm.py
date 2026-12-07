"""Client for the inner Qwen assistant.

Default: a local Ollama server (http://localhost:11434) with the model from OLLAMA_MODEL.
It is called through the OpenAI-compatible endpoint, POST {base_url}/chat/completions, which Ollama,
vLLM, LM Studio and most gateways provide.
For any other API, write a class with a `complete(messages) -> str` method and pass it to the generator.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = "http://localhost:11434/v1"   # Ollama's OpenAI-compatible endpoint
    model: str = "qwen3.8:27b"
    api_key: str = ""
    timeout: float = 300.0
    temperature: float = 0.2

    @classmethod
    def from_env(cls, *, vision: bool = False) -> "LLMConfig":
        """Uses the values written above. Optional overrides: OLLAMA_BASE_URL, OLLAMA_MODEL, VISION_MODEL,
        OLLAMA_API_KEY, OLLAMA_TIMEOUT. vision=True picks VISION_MODEL, used for messages with a photo."""
        env = os.environ
        base = env.get("OLLAMA_BASE_URL", "").strip().rstrip("/")
        if base and not base.endswith("/v1"):
            base += "/v1"
        model = env.get("OLLAMA_MODEL", "").strip() or cls.model
        if vision:
            model = env.get("VISION_MODEL", "").strip() or model
        return cls(
            base_url=base or cls.base_url,
            model=model,
            api_key=env.get("OLLAMA_API_KEY", ""),
            timeout=float(env.get("OLLAMA_TIMEOUT", cls.timeout)),
            temperature=cls.temperature,
        )


class ChatClient:
    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig.from_env()

    def complete(self, messages: list[dict]) -> str:
        cfg = self.config
        body = json.dumps({"model": cfg.model, "messages": messages, "temperature": cfg.temperature}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        req = urllib.request.Request(cfg.base_url.rstrip("/") + "/chat/completions", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=cfg.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise LLMError(f"assistant returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"cannot reach the assistant at {cfg.base_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise LLMError(f"assistant returned a non-JSON response: {exc}") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response shape from the assistant: {str(data)[:300]}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMError("assistant returned an empty answer")
        return content
