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
    """Robustly parse the first valid JSON object from an LLM response."""
    if not isinstance(text, str):
        raise ValueError("LLM 返回内容不是文本")
    decoder = json.JSONDecoder()
    best: dict[str, Any] | None = None
    best_len = -1

    def _consider(candidate: str) -> None:
        nonlocal best, best_len
        cleaned = candidate.strip()
        index = cleaned.find("{")
        while index != -1:
            try:
                obj, _ = decoder.raw_decode(cleaned[index:])
            except json.JSONDecodeError:
                index = cleaned.find("{", index + 1)
                continue
            if isinstance(obj, dict):
                size = len(json.dumps(obj, ensure_ascii=False))
                if size > best_len:
                    best, best_len = obj, size
            index = cleaned.find("{", index + 1)

    # Whole payload first (no fences / pure JSON).
    _consider(text)
    # Outer fence only: avoid truncating a JSON string that itself contains ```.
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, count=1)
    if stripped.endswith("```"):
        stripped = stripped[:-3]
    _consider(stripped)
    # Every fenced block as a fallback.
    for block in re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL):
        _consider(block)
    if best is not None:
        return best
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
            except httpx.HTTPStatusError as exc:
                # 4xx (except 429) are not transient; do not burn retries.
                if exc.response.status_code not in (429, 500, 502, 503, 504):
                    raise
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2 ** attempt))
                    continue
                break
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
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        payload = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            data = await self._post_with_retry(url, headers=headers, payload=payload)
        except httpx.HTTPStatusError as exc:
            # Some Ollama / inference gateways reject response_format with 400/422.
            if exc.response.status_code in (400, 422) and "response_format" in payload:
                fallback = dict(payload)
                fallback.pop("response_format", None)
                data = await self._post_with_retry(url, headers=headers, payload=fallback)
            else:
                raise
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
        url = f"{base}/models/{self.config.model.removeprefix('models/')}:generateContent"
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
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = (content or {}).get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ValueError("Gemini 响应缺少 parts.text")
        text = "".join(
            part.get("text", "")
            for part in parts
            if isinstance(part, dict) and part.get("text") and not part.get("thought")
        )
        if not text.strip():
            raise ValueError("Gemini 响应 parts.text 为空")
        return _extract_json_block(text)
