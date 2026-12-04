"""Unified async LLM client supporting OpenAI-compatible APIs (DeepSeek/Qwen/Ollama) and Gemini."""

from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from ..config import LLMConfig

_DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


#: A reasoning-block opening tag; residuals after removing complete blocks
#: mean the chain of thought did not close (see _extract_json_block).
_THINK_OPEN = re.compile(r"<think\b", re.IGNORECASE)


def _strip_outer_fence(text: str) -> str:
    """Remove one enclosing ``` / ```json fence, keeping the body intact."""
    lines = text.splitlines()
    if len(lines) < 2:
        return text
    if not lines[0].strip().lower().startswith("```"):
        return text
    if lines[-1].strip() != "```":
        return text
    return "\n".join(lines[1:-1]).strip()


def _extract_json_block(text: str) -> dict[str, Any]:
    """Extract the intended JSON object from an LLM response.

    Order matters: the raw payload is parsed first (a legal response that merely
    *mentions* a closing thinking tag must survive), then thinking blocks are
    removed, and each candidate is parsed via the whole payload, the last valid
    fenced block (models put the final answer at the end) and a linear
    raw_decode scan that advances past each decoded object.
    """
    if not isinstance(text, str):
        raise ValueError("LLM 返回内容不是文本")

    # 0) 整体即合法 JSON 时直接返回：JSON Mode 下这是常态，且贴吧正文里出现
    #    "</think>" 字样（讨论推理模型）并不会破坏它；若先做思考块清洗，从
    #    行首到该标签的合法 JSON 前半段会被整体截断。这里只做严格整段解析，
    #    不能用围栏/扫描回退，否则思考块里的示例 JSON 会被误当成答案。
    try:
        whole = json.loads(text.strip())
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, dict):
        return whole

    cleaned, explicit = re.subn(
        r"<think\b[^>]*>.*?</think\s*>", "", text, flags=re.DOTALL | re.IGNORECASE
    )
    # A reasoning model truncated by max_tokens answers with an unterminated
    # reasoning block; scanning that text would return the schema example from
    # inside the chain of thought as if it were the final answer. After removing
    # every complete block, a residual opening tag whose tail holds no closing
    # tag means the chain of thought did not close (truncated tail, a nested
    # tag, or a second truncated segment after a closed first one) — reject
    # instead of mining draft JSON from it. The closing tag may legitimately sit
    # inside the open tag's own [^>]* span (a deformed "</think\n>" that ends
    # the open tag), so the check is "<think exists, no </think...> after it"
    # rather than a plain residual-tag search.
    for match in _THINK_OPEN.finditer(cleaned):
        if not re.search(r"</think\s*>", cleaned[match.start():], flags=re.IGNORECASE):
            raise ValueError("LLM 推理块未闭合（可能被 max_tokens 截断）")
    if explicit:
        # 显式思考块已整体移除；正文里残留的 "</think>" 属于内容，不能再截断。
        candidates = [cleaned]
    else:
        # 隐式推理前缀：部分推理模型由服务端预填开标签、返回里只剩闭合标签，
        # 闭合标签之前的整段思考（常含 ```json 示例）需要丢弃；但保留未截断
        # 文本作为回退候选，以免误伤正文里仅被"引用"的该标签。
        implicit = re.sub(r"^.*?</think\s*>", "", text, count=1, flags=re.DOTALL | re.IGNORECASE)
        candidates = [implicit, text] if implicit != text else [text]
    for candidate in candidates:
        obj = _parse_json_candidate(candidate)
        if obj is not None:
            return obj
    raise ValueError("LLM 未返回合法 JSON 对象")


def _parse_json_candidate(chunk: str) -> dict[str, Any] | None:
    """Parse one candidate chunk; return the intended object or None."""
    stripped = chunk.strip()
    # 1) 整体即合法 JSON（JSON Mode 下常态）：先于围栏解析，
    #    否则字符串字段里回显的 ```json 片段会劫持外层对象。
    for candidate in (stripped, stripped.strip("`").strip()):
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj

    # 2) Whole payload wrapped in one fence: strip it before scanning blocks.
    #    The block regex is not aware of JSON string context, so a field quoting
    #    a ``` snippet would otherwise truncate the real object and let a later
    #    example win.
    unfenced = _strip_outer_fence(stripped)
    if unfenced != stripped:
        try:
            obj = json.loads(unfenced)
        except json.JSONDecodeError:
            obj = None
        if isinstance(obj, dict):
            return obj

    # 3) Last valid fenced block wins (models put the final answer at the end).
    # re.IGNORECASE: models emit ```JSON too, and a missed fence falls through to
    # the raw scan below, which prefers a trailing {...} over the real answer.
    blocks = re.findall(r"```(?:json)?\s*(.*?)```", chunk, flags=re.DOTALL | re.IGNORECASE)
    for block in reversed(blocks):
        try:
            obj = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj

    # 4) Linear scan over raw text; return the last complete object.
    decoder = json.JSONDecoder()
    index = chunk.find("{")
    last: dict[str, Any] | None = None
    while index != -1:
        try:
            obj, end = decoder.raw_decode(chunk, index)
        except json.JSONDecodeError:
            index = chunk.find("{", index + 1)
            continue
        if isinstance(obj, dict):
            last = obj
        index = chunk.find("{", end)
    return last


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
        retryable_status = {429, 500, 502, 503, 504}
        async with httpx.AsyncClient(timeout=self.config.timeout) as client:
            for attempt in range(3):
                try:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code in retryable_status and attempt < 2:
                        delay = 0.5 * (2 ** attempt)
                        if resp.status_code == 429:
                            retry_after = resp.headers.get("Retry-After", "")
                            try:
                                parsed = float(retry_after)
                            except (TypeError, ValueError):
                                parsed = None
                            if parsed is not None and math.isfinite(parsed) and parsed > 0:
                                delay = max(delay, min(parsed, 60.0, float(self.config.timeout)))
                        await asyncio.sleep(delay)
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise ValueError("LLM 响应不是 JSON 对象")
                    return data
                except (httpx.InvalidURL, httpx.UnsupportedProtocol):
                    # Permanent configuration error; retrying cannot help.
                    raise
                except httpx.HTTPStatusError as exc:
                    # 4xx (except 429) are not transient; do not burn retries.
                    if exc.response.status_code not in retryable_status:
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
        if isinstance(content, list):
            # OpenRouter/LiteLLM style: [{"type": "text", "text": "..."}]
            # Skip reasoning segments: gateways such as OpenRouter/LiteLLM return
            # an untagged thinking part next to the answer, and concatenating it
            # prepends chain-of-thought to the JSON payload.
            content = "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
                and isinstance(part.get("text"), str)
                and part.get("type") in (None, "text", "output_text")
                and not part.get("thought")
            )
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM 响应 content 为空")
        return _extract_json_block(content)

    async def _call_gemini(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        base = (self.config.base_url or _DEFAULT_GEMINI_BASE).rstrip("/")
        try:
            host = (urlparse(base).hostname or "").lower()
        except ValueError:
            host = ""
        if host == "api.openai.com" or host.endswith(".openai.com"):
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
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and not part.get("thought")
        )
        if not text.strip():
            raise ValueError("Gemini 响应 parts.text 为空")
        return _extract_json_block(text)
