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
#: A reasoning-block closing tag; only matches OUTSIDE a complete top-level
#: JSON object count as real closures (BUG-04).
_THINK_CLOSE = re.compile(r"</think\s*>", re.IGNORECASE)


def _unclosed_think_error(text: str) -> bool:
    """True when the response is a truncated reasoning block (H-06 判定规则).

    A think-block open tag that has no closing tag after it marks a truncated
    chain of thought — unless the tag itself sits INSIDE an already complete
    top-level JSON object (quoted Tieba prose), which must not be rejected.
    """
    spans = _top_level_json_spans(text)

    def _inside(pos: int) -> bool:
        return any(start < pos < end for start, end in spans)

    for match in _THINK_OPEN.finditer(text):
        if _inside(match.start()):
            continue  # 开标签落在完整对象内部（字符串字段引用贴吧原文）：引用。
        # BUG-04: 只有落在 JSON 对象之外的闭合标签才算真闭合——思考链里引用
        # 的 "</think>" 不能让被 max_tokens 截断的响应蒙混过关。
        if not any(not _inside(c.start()) for c in _THINK_CLOSE.finditer(text, match.end())):
            # 无对象外闭合：响应是截断的思维链，其中的草稿 JSON 不得当作答案。
            return True
    return False




#: 行首围栏（可带 json 语言标签、行尾空白）。闭合围栏同样满足该模式，
#: 扫描时靠「其后是否仅空白 + {」区分开合。
_FENCE_LINE = re.compile(r"(?m)^[ \t]*```[ \t]*(?:json)?[ \t]*\r?$", re.IGNORECASE)
#: JSON 之后必须紧跟独立成行的裸闭合围栏；下一块的开围栏带语言标签，
#: 因此不会被误判为闭合。
_FENCE_CLOSE_AFTER = re.compile("[ \t]*\r?\n[ \t]*```[ \t]*(?:\r?\n|$)")

#: JSON 的三个字面量；被 max_tokens 截断时会留下它们的前缀（"tru" / "nul"）。
_JSON_LITERALS = ("true", "false", "null")


#: 被截断的数字尾巴（指数位断在中间）：1e / 1e+ / 1E- / 1e+5 的前缀片段。
_JSON_NUMBER_TAIL = re.compile(r"[0-9]*[eE][+-]?[0-9]*")


def _tail_is_truncated(tail: str) -> bool:
    """True when what follows the decode error is a cut-off literal/number/empty tail."""
    text = tail.strip()
    if not text:
        return True
    if any(literal.startswith(text) for literal in _JSON_LITERALS):
        return True
    # 科学计数法在指数位被 max_tokens 截断时，raw_decode 报 "Expecting value" 且
    # 错误点落在 e/E 上（距末尾 1~3 字符），前面两条判据都命不中。
    return _JSON_NUMBER_TAIL.fullmatch(text) is not None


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


def _top_level_json_spans(text: str) -> list[tuple[int, int]]:
    """Return [(start, end)] of every complete top-level JSON object in text."""
    decoder = json.JSONDecoder()
    spans: list[tuple[int, int]] = []
    index = text.find("{")
    while index != -1:
        try:
            _, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index = text.find("{", index + 1)
            continue
        spans.append((index, end))
        index = text.find("{", end)
    return spans


#: A complete reasoning block (<think ...> ... </think>); removal is only safe
#: when it does not sit inside a JSON object (see _strip_think_outside_json).
_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.DOTALL | re.IGNORECASE)


def _strip_think_outside_json(text: str) -> tuple[str, bool]:
    """Remove complete think blocks that sit OUTSIDE every top-level JSON object.

    BUG-03: the old whole-text regex was blind to JSON string context, so a post
    that merely quoted a think tag (a very plausible evidence_quotes value) was
    silently truncated, and a pair of tags split across two fields could swallow
    every key in between. A match that falls inside a complete top-level object
    is quoted content and must be kept verbatim.
    """
    spans = _top_level_json_spans(text)

    def _inside(pos: int) -> bool:
        return any(start < pos < end for start, end in spans)

    pieces: list[str] = []
    last = 0
    removed = False
    for open_m in _THINK_OPEN.finditer(text):
        if open_m.start() < last:
            continue  # 已被上一次清理整体移除
        if _inside(open_m.start()):
            # 开标签落在完整顶层 JSON 对象内部：字符串字段引用的贴吧原文，
            # 必须整体保留（NEW-01）。
            continue
        # BUG-04: 闭合取「对象之外的首个 </think>」，JSON 字符串内的伪闭合
        # 不构成推理块边界，否则会把合法对象截断成草稿残片。
        close_m = next(
            (c for c in _THINK_CLOSE.finditer(text, open_m.end()) if not _inside(c.start())),
            None,
        )
        if close_m is None:
            continue  # 未闭合：由 _unclosed_think_error 拒绝，不在此清理。
        pieces.append(text[last:open_m.start()])
        last = close_m.end()
        removed = True
    if not removed:
        return text, False
    pieces.append(text[last:])
    return "".join(pieces), True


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
    stripped = text.strip()
    # H-05/H-06: 对裸文本与一层围栏包裹的整段都先做严格解析——带围栏/前缀的
    # 合法 JSON 引用 <think>/</think> 文本不应触发思考块清洗与未闭合判定。
    for candidate in (stripped, _strip_outer_fence(stripped)):
        try:
            whole = json.loads(candidate)
        except json.JSONDecodeError:
            whole = None
        if isinstance(whole, dict):
            return whole

    # M-10 截断判定先于任何 raw_decode 挖掘：开标签在首个完整对象之前且无
    # 闭合 = 整个响应是截断的思维链，其中的草稿 JSON 不得当作答案；开标签
    # 落在完整对象内部（字符串字段引用贴吧原文）= 引用，不拒绝。
    if _unclosed_think_error(text):
        raise ValueError("LLM 推理块未闭合（可能被 max_tokens 截断）")

    cleaned, explicit = _strip_think_outside_json(text)
    if explicit:
        # 显式思考块已整体移除；正文里残留的 "</think>" 属于内容，不能再截断。
        candidates = [cleaned]
    else:
        # 隐式推理前缀：部分推理模型由服务端预填开标签、返回里只剩闭合标签，
        # 闭合标签之前的整段思考（常含 ```json 示例）需要丢弃；但保留未截断
        # 文本作为回退候选，以免误伤正文里仅被"引用"的该标签。
        implicit = re.sub(r"^.*?</think\s*>", "", text, count=1, flags=re.DOTALL | re.IGNORECASE)
        candidates = [implicit, text] if implicit != text else [text]
    for i, candidate in enumerate(candidates):
        # H-05: 隐式清洗候选是截断残片，禁止退化到 raw_decode 抓取任意内层
        # 子对象——那会把残缺的内层字典当作最终答案，且永远不会回退尝试
        # 原始 text。仅允许严格整段/围栏解析。
        # strict 仅作用于隐式残片候选（implicit）；显式清洗后的正文是完整
        # 响应，保留 raw_decode 回退。
        obj = _parse_json_candidate(candidate, strict=(not explicit and candidates[0] is not text and i == 0))
        if obj is not None:
            return obj
    raise ValueError("LLM 未返回合法 JSON 对象")


def _parse_json_candidate(chunk: str, *, strict: bool = False) -> dict[str, Any] | None:
    """Parse one candidate chunk; return the intended object or None.

    strict 禁用末位的 raw_decode 线性扫描（用于截断残片候选，防止挖出
    内层子对象冒充答案）。
    """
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

    # 3) 围栏感知提取（M-13/H-07）：顺序扫描行首围栏，只有「开围栏行 →
    #    仅空白 → { → 完整 JSON → 独立成行的裸闭合围栏」这一条链成立才采纳，
    #    采纳后跳至闭合围栏之后继续扫描。旧实现用正则同时匹配开/闭围栏、
    #    用 find 跨正文搜 {，且把带语言标签的下一块开围栏当成闭合围栏，
    #    结果正文里散落的 {...} 会覆盖真正的答案。
    decoder = json.JSONDecoder()
    fence_found: dict[str, Any] | None = None
    pos = 0
    while True:
        opening = _FENCE_LINE.search(chunk, pos)
        if opening is None:
            break
        lead = re.match(r"[ \t\r\n]*", chunk[opening.end():])
        body_start = opening.end() + (lead.end() if lead else 0)
        if body_start >= len(chunk) or chunk[body_start] != "{":
            # 这是一个闭合围栏（或非 JSON 代码块）：跳过该行继续扫描。
            pos = opening.end()
            continue
        try:
            obj, end = decoder.raw_decode(chunk, body_start)
        except json.JSONDecodeError:
            pos = opening.end()
            continue
        closing = _FENCE_CLOSE_AFTER.match(chunk[end:])
        if isinstance(obj, dict) and closing is not None:
            fence_found = obj
            pos = end + closing.end()
            continue
        pos = opening.end()
    if fence_found is not None:
        return fence_found

    # 3b) Last valid fenced block wins (models put the final answer at the end).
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

    if strict:
        return None

    # 4) Linear scan over raw text; return the last complete object.
    index = chunk.find("{")
    first_index = index
    last: dict[str, Any] | None = None
    while index != -1:
        try:
            obj, end = decoder.raw_decode(chunk, index)
        except json.JSONDecodeError as exc:
            # M-06: 顶层对象在起始处即解码失败、且错误可判定为「文本被截断」
            # （错误点在末尾，或落在未闭合字符串里），向内推进只会捞到未闭合
            # 外层对象里的内层子对象冒充顶层答案——直接判定截断，不向内扫描。
            # R16-M03: 顶层在 true/false/null 字面量中途被截断时，exc.pos 指向
            # 字面量首字符（距末尾 2~4 字符）、msg 为 "Expecting value"，只靠
            # 末尾位置与未闭合字符串判不出来；再比对残留尾巴是否为字面量前缀。
            truncated_tail = (
                exc.pos >= len(chunk) - 1
                or "Unterminated string" in exc.msg
                or _tail_is_truncated(chunk[exc.pos:])
            )
            if index == first_index and truncated_tail:
                return None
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
