"""Google Gemini provider adapter (via the official `google-genai` SDK).

Supports:
- Structured outputs (`.messages.parse`) using Gemini's `response_schema` /
  `response_json_schema`, with a clean JSON-mode fallback for complex schemas.
- Async streaming (`.messages.stream`) with live text deltas, thinking
  summaries (`ThinkingConfig(include_thoughts=True)`), MCP tool calling,
  token usage tracking, and Gemini thought-signature preservation across
  multi-turn tool loops.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError

from .base import LLMProvider
from .errors import (
    LLMAuthError,
    LLMBadRequestError,
    LLMConnectionError,
    LLMError,
    LLMNotFoundError,
    LLMPromptTooLongError,
    LLMThinkingUnsupportedError,
    LLMTimeoutError,
    LLMTokenLimitError,
)
from .types import (
    InputJsonDelta,
    ModelOption,
    NormalizedMessage,
    ParsedResponse,
    StreamEvent,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolUseBlock,
    Usage,
)

# Gemini's standard max output token cap (prevents unnecessary 400 retries
# when the engine passes Claude's 128k ceiling).
GEMINI_MAX_OUTPUT_TOKENS = 65_536

_JSON_FENCE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_MAX_TOKENS_HINT = re.compile(r"(?:max[_\s]*output[_\s]*tokens|maximum).*?(\d{4,6})", re.IGNORECASE)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    match = _JSON_FENCE.match(text)
    return match.group(1).strip() if match else text


def _encode_sig(sig: bytes | None) -> str | None:
    if not sig:
        return None
    return base64.b64encode(sig).decode("ascii")


def _decode_sig(sig: str | None) -> bytes | None:
    if not sig:
        return None
    try:
        return base64.b64decode(sig.encode("ascii"))
    except Exception:  # noqa: BLE001
        return None


def _clean_json_schema(schema: Any) -> Any:
    """Remove top-level `$schema` metadata that some Gemini validators reject."""
    if isinstance(schema, dict):
        return {k: _clean_json_schema(v) for k, v in schema.items() if k != "$schema"}
    if isinstance(schema, list):
        return [_clean_json_schema(item) for item in schema]
    return schema


def _tool_names_by_id(messages: list[dict[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tid = block.get("id")
                name = block.get("name")
                if isinstance(tid, str) and isinstance(name, str):
                    mapping[tid] = name
    return mapping


def _to_gemini_contents(messages: list[dict[str, Any]]) -> list[genai_types.Content]:
    """Translate Anthropic-style `messages` into Gemini `Content` objects."""
    tool_names = _tool_names_by_id(messages)
    contents: list[genai_types.Content] = []
    for msg in messages:
        role = "model" if msg.get("role") == "assistant" else "user"
        raw_content = msg.get("content")
        parts: list[genai_types.Part] = []
        if isinstance(raw_content, str):
            if raw_content:
                parts.append(genai_types.Part.from_text(text=raw_content))
        elif isinstance(raw_content, list):
            for block in raw_content:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "text":
                    text = block.get("text") or ""
                    sig = _decode_sig(block.get("thought_signature"))
                    if text or sig:
                        parts.append(genai_types.Part(text=text, thought_signature=sig))
                elif kind == "thinking":
                    sig = _decode_sig(block.get("signature"))
                    thought_text = block.get("thinking") or ""
                    # Only echo signed thought parts back to Gemini; unsigned
                    # thoughts from another model aren't valid thought blocks.
                    if sig is not None:
                        parts.append(genai_types.Part(text=thought_text, thought=True, thought_signature=sig))
                elif kind == "tool_use":
                    sig = _decode_sig(block.get("thought_signature"))
                    fc = genai_types.FunctionCall(
                        id=block.get("id"),
                        name=block.get("name"),
                        args=block.get("input") if isinstance(block.get("input"), dict) else {},
                    )
                    parts.append(genai_types.Part(function_call=fc, thought_signature=sig))
                elif kind == "tool_result":
                    tid = block.get("tool_use_id") or ""
                    name = tool_names.get(tid, "tool")
                    result_content = block.get("content")
                    if isinstance(result_content, list):
                        text_pieces = [
                            str(item.get("text", ""))
                            for item in result_content
                            if isinstance(item, dict) and item.get("type") == "text"
                        ]
                        result_str = "\n".join(text_pieces)
                    else:
                        result_str = "" if result_content is None else str(result_content)
                    payload = {"error": result_str} if block.get("is_error") else {"result": result_str}
                    fr = genai_types.FunctionResponse(id=tid or None, name=name, response=payload)
                    parts.append(genai_types.Part(function_response=fr))
        if not parts:
            parts.append(genai_types.Part.from_text(text=" "))
        contents.append(genai_types.Content(role=role, parts=parts))
    return contents


def _to_gemini_tools(tools: list[dict[str, Any]] | None) -> list[genai_types.Tool] | None:
    if not tools:
        return None
    decls = [
        genai_types.FunctionDeclaration(
            name=tool["name"],
            description=tool.get("description") or "",
            parameters_json_schema=_clean_json_schema(tool.get("input_schema") or {"type": "object", "properties": {}}),
        )
        for tool in tools
    ]
    return [genai_types.Tool(function_declarations=decls)]


def _to_gemini_tool_config(tool_choice: dict[str, Any] | None) -> genai_types.ToolConfig | None:
    if not tool_choice:
        return None
    kind = tool_choice.get("type")
    if kind == "none":
        mode = genai_types.FunctionCallingConfigMode.NONE
    elif kind == "any":
        mode = genai_types.FunctionCallingConfigMode.ANY
    else:
        mode = genai_types.FunctionCallingConfigMode.AUTO
    return genai_types.ToolConfig(function_calling_config=genai_types.FunctionCallingConfig(mode=mode))


def _is_transient_gemini_error(exc: Exception) -> bool:
    if isinstance(exc, genai_errors.ServerError):
        return True
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in (500, 502, 503, 504):
            return True
        lower = str(exc).lower()
        return "unavailable" in lower or "high demand" in lower or "overloaded" in lower
    return False


def _clean_api_message(exc: genai_errors.APIError) -> str:
    msg = getattr(exc, "message", None)
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    return str(exc)


def _translate_error(exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        clean = _clean_api_message(exc)
        lower = f"{clean} {exc}".lower()
        if code in (401, 403) or "api key" in lower or "permission denied" in lower or "unauthenticated" in lower:
            return LLMAuthError(f"Google Gemini authentication failed: {clean}")
        if code == 404 or "not found" in lower or "is not found for api version" in lower:
            return LLMNotFoundError(clean)
        if code == 503 or "high demand" in lower or "overloaded" in lower or "unavailable" in lower:
            return LLMError(
                f"Google Gemini is temporarily overloaded (503): {clean} Try again in a moment, or try another model like gemini-2.5-flash."
            )
        if code == 429 or "resource_exhausted" in lower or "quota" in lower or "rate limit" in lower:
            return LLMError(
                f"Google Gemini rate limit reached (429): {clean} Wait a moment or switch to a Flash / Flash Lite model."
            )
        if code == 400 or isinstance(exc, genai_errors.ClientError):
            if "thinking" in lower and ("not support" in lower or "invalid" in lower or "budget" in lower):
                return LLMThinkingUnsupportedError(clean)
            if (
                "exceeds the maximum number of tokens" in lower
                or "input token count" in lower
                or "prompt is too long" in lower
                or "context length" in lower
                or "request payload size exceeds" in lower
            ):
                return LLMPromptTooLongError(clean)
            if "max_output_tokens" in lower or "max output tokens" in lower:
                match = _MAX_TOKENS_HINT.search(clean)
                allowed = int(match.group(1)) if match else None
                return LLMTokenLimitError(clean, max_allowed=allowed)
            return LLMBadRequestError(clean)
        return LLMError(f"Google Gemini returned an error ({code or 'error'}): {clean}")
    if isinstance(exc, TimeoutError):
        return LLMTimeoutError(str(exc))
    if isinstance(exc, ConnectionError):
        return LLMConnectionError(str(exc))
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return LLMTimeoutError(str(exc))
    if "connect" in name or "transport" in name or "remoteprotocol" in name:
        return LLMConnectionError(str(exc))
    return LLMError(str(exc))


def _is_schema_error(exc: Exception) -> bool:
    lower = str(exc).lower()
    return any(
        hint in lower
        for hint in (
            "schema",
            "additionalproperties",
            "additional_properties",
            "nesting depth",
            "too many states",
            "unsupported",
            "invalid json schema",
        )
    )


def _usage_from_metadata(meta: Any) -> Usage:
    if meta is None:
        return Usage()
    prompt_tokens = int(getattr(meta, "prompt_token_count", 0) or 0)
    cand_tokens = int(getattr(meta, "candidates_token_count", 0) or 0)
    thought_tokens = int(getattr(meta, "thoughts_token_count", 0) or 0)
    cached_tokens = int(getattr(meta, "cached_content_token_count", 0) or 0)
    return Usage(
        input_tokens=prompt_tokens,
        output_tokens=cand_tokens + thought_tokens,
        cache_read_input_tokens=cached_tokens,
    )


def _map_finish_reason(reason: Any, has_tool_use: bool) -> str | None:
    if has_tool_use:
        return "tool_use"
    if reason is None:
        return None
    name = getattr(reason, "name", str(reason)).upper()
    if "MAX_TOKENS" in name:
        return "max_tokens"
    if "STOP" in name or "FINISH_REASON_UNSPECIFIED" not in name:
        return "end_turn"
    return None


# Short retries on transient 503/high-demand spikes before any tokens stream.
_TRANSIENT_BACKOFF_SECONDS = (1.5, 3.0)


class _GeminiSyncMessages:
    def __init__(self, api_key: str | None, base_url: str | None) -> None:
        self._api_key = api_key
        self._base_url = base_url

    def _client(self) -> genai.Client:
        if not self._api_key:
            raise LLMAuthError(
                "GEMINI_API_KEY is not set. Add GEMINI_API_KEY=... to backend/.env "
                "(or export it in your shell) to use Google Gemini."
            )
        http_opts = genai_types.HttpOptions(base_url=self._base_url) if self._base_url else None
        return genai.Client(api_key=self._api_key, http_options=http_opts)

    def parse(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[BaseModel],
    ) -> ParsedResponse:
        client = self._client()
        contents = _to_gemini_contents(messages)
        capped_tokens = min(max_tokens, GEMINI_MAX_OUTPUT_TOKENS)

        def _call(config: genai_types.GenerateContentConfig) -> Any:
            for attempt in range(len(_TRANSIENT_BACKOFF_SECONDS) + 1):
                try:
                    return client.models.generate_content(model=model, contents=contents, config=config)
                except Exception as exc:  # noqa: BLE001
                    if attempt < len(_TRANSIENT_BACKOFF_SECONDS) and _is_transient_gemini_error(exc):
                        time.sleep(_TRANSIENT_BACKOFF_SECONDS[attempt])
                        continue
                    raise
            raise AssertionError("unreachable")

        response = None
        # Attempt 1: native Pydantic response_schema
        try:
            response = _call(
                genai_types.GenerateContentConfig(
                    system_instruction=system,
                    max_output_tokens=capped_tokens,
                    response_mime_type="application/json",
                    response_schema=output_format,
                )
            )
        except Exception as exc:  # noqa: BLE001
            if not (isinstance(exc, (ValueError, TypeError)) or _is_schema_error(exc)):
                raise _translate_error(exc) from exc
            # Attempt 2: explicit JSON Schema via response_json_schema
            try:
                response = _call(
                    genai_types.GenerateContentConfig(
                        system_instruction=system,
                        max_output_tokens=capped_tokens,
                        response_mime_type="application/json",
                        response_json_schema=_clean_json_schema(output_format.model_json_schema()),
                    )
                )
            except Exception as exc2:  # noqa: BLE001
                if not (isinstance(exc2, (ValueError, TypeError)) or _is_schema_error(exc2)):
                    raise _translate_error(exc2) from exc2
                # Attempt 3: plain JSON mode with schema embedded in system prompt
                schema_json = json.dumps(output_format.model_json_schema())
                augmented_system = (
                    f"{system}\n\nRespond ONLY with a single valid JSON object matching this JSON Schema:\n{schema_json}"
                )
                try:
                    response = _call(
                        genai_types.GenerateContentConfig(
                            system_instruction=augmented_system,
                            max_output_tokens=capped_tokens,
                            response_mime_type="application/json",
                        )
                    )
                except Exception as exc3:  # noqa: BLE001
                    raise _translate_error(exc3) from exc3

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, output_format):
            return ParsedResponse(parsed_output=parsed)

        raw_text = getattr(response, "text", None) or ""
        if not raw_text.strip():
            return ParsedResponse(parsed_output=None)
        try:
            validated = output_format.model_validate_json(_strip_json_fences(raw_text))
        except ValidationError:
            raise
        return ParsedResponse(parsed_output=validated)


class GeminiSyncClient:
    def __init__(self, api_key: str | None, base_url: str | None = None) -> None:
        self.messages = _GeminiSyncMessages(api_key, base_url)


class _GeminiStream:
    """Async context manager translating `generate_content_stream` chunks
    into the normalized stream events consumed by `engine.agent_call`."""

    def __init__(self, client: genai.Client, request: dict[str, Any]) -> None:
        self._client = client
        self._request = request
        self._raw_stream: AsyncIterator[Any] | None = None
        self._usage = Usage()
        self._started = False
        self._text_parts: list[str] = []
        self._thinking_parts: list[str] = []
        self._thinking_sig: str = ""
        self._text_sig: str | None = None
        self._tool_uses: list[ToolUseBlock] = []
        self._finish_reason: Any = None
        self._tool_counter = 0

    def _build_config(self) -> genai_types.GenerateContentConfig:
        req = self._request
        max_tokens = min(int(req.get("max_tokens") or GEMINI_MAX_OUTPUT_TOKENS), GEMINI_MAX_OUTPUT_TOKENS)
        kwargs: dict[str, Any] = {
            "system_instruction": req.get("system"),
            "max_output_tokens": max_tokens,
        }
        tools = _to_gemini_tools(req.get("tools"))
        if tools:
            kwargs["tools"] = tools
        tool_config = _to_gemini_tool_config(req.get("tool_choice"))
        if tool_config:
            kwargs["tool_config"] = tool_config
        if req.get("thinking"):
            kwargs["thinking_config"] = genai_types.ThinkingConfig(include_thoughts=True)
        return genai_types.GenerateContentConfig(**kwargs)

    async def __aenter__(self) -> "_GeminiStream":
        contents = _to_gemini_contents(self._request["messages"])
        config = self._build_config()
        for attempt in range(len(_TRANSIENT_BACKOFF_SECONDS) + 1):
            try:
                self._raw_stream = await self._client.aio.models.generate_content_stream(
                    model=self._request["model"],
                    contents=contents,
                    config=config,
                )
                return self
            except Exception as exc:  # noqa: BLE001
                if attempt < len(_TRANSIENT_BACKOFF_SECONDS) and _is_transient_gemini_error(exc):
                    await asyncio.sleep(_TRANSIENT_BACKOFF_SECONDS[attempt])
                    continue
                raise _translate_error(exc) from exc
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        close = getattr(self._raw_stream, "aclose", None)
        if callable(close):
            try:
                await close()
            except Exception:  # noqa: BLE001
                pass

    def _snapshot(self, *, final: bool) -> NormalizedMessage:
        blocks: list[Any] = []
        if self._thinking_parts or self._thinking_sig:
            blocks.append(ThinkingBlock(thinking="".join(self._thinking_parts), signature=self._thinking_sig))
        if self._text_parts or self._text_sig:
            blocks.append(TextBlock(text="".join(self._text_parts), thought_signature=self._text_sig))
        blocks.extend(self._tool_uses)
        stop_reason = _map_finish_reason(self._finish_reason, bool(self._tool_uses)) if final else None
        return NormalizedMessage(
            content=blocks,
            usage=Usage(
                input_tokens=self._usage.input_tokens,
                output_tokens=self._usage.output_tokens,
                cache_read_input_tokens=self._usage.cache_read_input_tokens,
                cache_creation_input_tokens=self._usage.cache_creation_input_tokens,
            ),
            stop_reason=stop_reason,
        )

    @property
    def current_message_snapshot(self) -> NormalizedMessage:
        return self._snapshot(final=False)

    async def get_final_message(self) -> NormalizedMessage:
        return self._snapshot(final=True)

    async def __aiter__(self) -> AsyncIterator[StreamEvent]:
        assert self._raw_stream is not None
        any_chunk = False
        try:
            async for chunk in self._raw_stream:
                any_chunk = True
                meta = getattr(chunk, "usage_metadata", None)
                if meta is not None:
                    self._usage = _usage_from_metadata(meta)
                    if not self._started:
                        self._started = True
                        yield StreamEvent(type="message_start", message=NormalizedMessage(usage=self._usage))
                    else:
                        yield StreamEvent(type="message_delta", usage=self._usage)

                candidates = getattr(chunk, "candidates", None) or []
                if not candidates:
                    continue
                cand = candidates[0]
                if getattr(cand, "finish_reason", None) is not None:
                    self._finish_reason = cand.finish_reason
                content = getattr(cand, "content", None)
                parts = getattr(content, "parts", None) or []
                for part in parts:
                    sig_b64 = _encode_sig(getattr(part, "thought_signature", None))
                    is_thought = bool(getattr(part, "thought", False))
                    text = getattr(part, "text", None)
                    fc = getattr(part, "function_call", None)
                    if is_thought:
                        if sig_b64:
                            self._thinking_sig = sig_b64
                        if text:
                            self._thinking_parts.append(text)
                            yield StreamEvent(type="content_block_delta", delta=ThinkingDelta(thinking=text))
                    elif fc is not None:
                        self._tool_counter += 1
                        call_id = getattr(fc, "id", None) or f"gemini_call_{self._tool_counter}"
                        name = getattr(fc, "name", None) or ""
                        args = dict(getattr(fc, "args", None) or {})
                        self._tool_uses.append(
                            ToolUseBlock(id=call_id, name=name, input=args, thought_signature=sig_b64)
                        )
                        yield StreamEvent(
                            type="content_block_delta",
                            delta=InputJsonDelta(partial_json=json.dumps(args)),
                        )
                    elif text is not None:
                        if sig_b64:
                            self._text_sig = sig_b64
                        if text:
                            self._text_parts.append(text)
                            yield StreamEvent(type="content_block_delta", delta=TextDelta(text=text))
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc) from exc

        if not any_chunk:
            raise AssertionError("Gemini returned an empty stream")
        yield StreamEvent(type="content_block_stop")


class _GeminiAsyncMessages:
    def __init__(self, client: genai.Client) -> None:
        self._client = client

    def stream(self, **request: Any) -> _GeminiStream:
        return _GeminiStream(self._client, request)


class GeminiAsyncClient:
    def __init__(self, api_key: str | None, base_url: str | None = None) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._client: genai.Client | None = None
        self.messages: _GeminiAsyncMessages | None = None

    async def __aenter__(self) -> "GeminiAsyncClient":
        if not self._api_key:
            raise LLMAuthError(
                "GEMINI_API_KEY is not set. Add GEMINI_API_KEY=... to backend/.env "
                "(or export it in your shell) to use Google Gemini."
            )
        http_opts = genai_types.HttpOptions(base_url=self._base_url) if self._base_url else None
        self._client = genai.Client(api_key=self._api_key, http_options=http_opts)
        self.messages = _GeminiAsyncMessages(self._client)
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        if self._client is not None:
            aclose = getattr(getattr(self._client, "aio", None), "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except Exception:  # noqa: BLE001
                    pass
            self._client = None


class GeminiProvider(LLMProvider):
    id = "gemini"
    label = "Google Gemini"
    env_var = "GEMINI_API_KEY"
    alt_env_vars = ("GOOGLE_API_KEY",)
    requires_api_key = True
    default_model = "gemini-2.5-pro"
    supports_base_url = True
    suggested_models = (
        ModelOption(id="gemini-3.8-flash", label="Gemini 3.8 Flash"),
        ModelOption(id="gemini-2.5-flash", label="Gemini 2.5 Flash"),
        ModelOption(id="gemini-2.5-pro", label="Gemini 2.5 Pro"),
        ModelOption(id="gemini-2.5-flash-lite", label="Gemini 2.5 Flash Lite"),
        ModelOption(id="gemini-3-flash-preview", label="Gemini 3 Flash (Preview)"),
        ModelOption(id="gemini-3-pro-preview", label="Gemini 3 Pro (Preview)"),
    )

    def create_sync_client(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> GeminiSyncClient:
        return GeminiSyncClient(self.resolve_api_key(env), self.resolve_base_url(base_url, env))

    def create_async_client_factory(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> Callable[[], GeminiAsyncClient]:
        api_key = self.resolve_api_key(env)
        resolved_url = self.resolve_base_url(base_url, env)
        return lambda: GeminiAsyncClient(api_key, resolved_url)

    def ping(
        self,
        *,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        key = (api_key or "").strip() or self.resolve_api_key(env)
        if not key:
            raise LLMAuthError(
                "GEMINI_API_KEY is not set. Paste your key in Settings or add it to backend/.env."
            )
        resolved_url = self.resolve_base_url(base_url, env)
        http_opts = genai_types.HttpOptions(base_url=resolved_url, timeout=20_000) if resolved_url else genai_types.HttpOptions(timeout=20_000)
        client = genai.Client(api_key=key, http_options=http_opts)
        try:
            client.models.generate_content(
                model=model,
                contents="Reply with OK.",
                config=genai_types.GenerateContentConfig(max_output_tokens=16),
            )
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc) from exc
