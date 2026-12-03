"""Unified async LLM client supporting OpenAI-compatible APIs (DeepSeek/Qwen/Ollama) and Gemini."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from ..config import LLMConfig

_DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


def _extract_json_block(text: str) -> dict[str, Any]:
    """Robustly parse the first JSON object from an LLM response."""
    if not isinstance(text, str):
        raise ValueError("LLM 返回内容不是文本")
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    decoder = json.JSONDecoder()
    index = cleaned.find("{")
    while index != -1:
        try:
            obj, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            index = cleaned.find("{", index + 1)
            continue
        if isinstance(obj, dict):
            return obj
        index = cleaned.find("{", index + 1)
    raise ValueError("LLM 未返回合法 JSON 对象")


class AsyncLLMClient:
    """Dependency-light async LLM client built on httpx."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        if not self.config.is_configured:
            raise RuntimeError("LLM API key is not configured.")

        if self.config.provider == "gemini":
            return await self._call_gemini(system_prompt, user_prompt)
        return await self._call_openai_compatible(system_prompt, user_prompt)

    async def _post_with_retry(self, url: str, *, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=self.config.timeout) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(0.5 * (2 ** attempt))
                    continue
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError("LLM 响应不是 JSON 对象")
                return data
            except (httpx.HTTPError, ValueError) as exc:
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2 ** attempt))
                    continue
                break
        raise last_exc or RuntimeError("LLM 请求失败")

    async def _call_openai_compatible(
        self, system_prompt: str, user_prompt: str
    ) -> dict[str, Any]:
        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        data = await self._post_with_retry(url, headers=headers, payload=payload)
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("LLM 响应缺少 choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM 响应 content 为空")
        return _extract_json_block(content)

    async def _call_gemini(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        base = (self.config.base_url or _DEFAULT_GEMINI_BASE).rstrip("/")
        if "openai.com" in base:
            # Mislabelled default: never send a Gemini key to OpenAI.
            base = _DEFAULT_GEMINI_BASE
        url = f"{base}/models/{self.config.model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.api_key,
        }
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": self.config.temperature,
                "responseMimeType": "application/json",
            },
        }
        data = await self._post_with_retry(url, headers=headers, payload=payload)
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Gemini 响应缺少 candidates（可能被安全拦截）")
        parts = candidates[0].get("content", {}).get("parts") if isinstance(candidates[0], dict) else None
        if not isinstance(parts, list) or not parts or "text" not in parts[0]:
            raise ValueError("Gemini 响应缺少 parts.text")
        return _extract_json_block(parts[0]["text"])
