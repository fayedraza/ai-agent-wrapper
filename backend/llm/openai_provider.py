"""OpenAI and OpenAI-compatible provider adapter (via the official `openai` SDK).

One adapter powers:
- OpenAI (`openai`)
- OpenRouter (`openrouter`, default base URL `https://openrouter.ai/api/v1`)
- Ollama (`ollama`, default base URL `http://localhost:11434/v1`, no API key required)
- Any custom OpenAI-compatible server (`openai_compatible`)

Supports structured outputs (`.messages.parse`, with JSON-object fallback for
servers that don't implement strict `json_schema`) and async streaming with
MCP tool calls and reasoning deltas (`reasoning_content` / `reasoning`).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

import openai
from pydantic import BaseModel, ValidationError

from .base import LLMProvider
from .errors import (
    LLMAuthError,
    LLMBadRequestError,
    LLMConnectionError,
    LLMError,
    LLMNotFoundError,
    LLMPromptTooLongError,
    LLMTimeoutError,
    LLMTokenLimitError,
)
from .types import (
    InputJsonDelta,
    ModelOption,
    NormalizedMessage,
    ParsedResponse,
    ProviderId,
    StreamEvent,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolUseBlock,
    Usage,
)

OPENAI_DEFAULT_MAX_OUTPUT_TOKENS = 32_768

_JSON_FENCE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_MAX_TOKENS_HINT = re.compile(r"at most (\d+)|maximum.*?(\d{3,6}) tokens", re.IGNORECASE)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    match = _JSON_FENCE.match(text)
    return match.group(1).strip() if match else text


def _to_openai_messages(system: str | None, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate Anthropic-style `messages` into OpenAI Chat Completions messages."""
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            continue
        if role == "assistant":
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "text":
                    text_parts.append(str(block.get("text") or ""))
                elif kind == "tool_use":
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or ""),
                            "type": "function",
                            "function": {
                                "name": str(block.get("name") or ""),
                                "arguments": json.dumps(block.get("input") or {}),
                            },
                        }
                    )
            entry: dict[str, Any] = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
            if tool_calls:
                entry["tool_calls"] = tool_calls
            out.append(entry)
        else:
            # User message may carry tool_result blocks (which become role="tool"
            # messages in OpenAI) plus optional trailing text blocks.
            text_parts = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "tool_result":
                    raw_res = block.get("content")
                    if isinstance(raw_res, list):
                        res_text = "\n".join(
                            str(item.get("text", ""))
                            for item in raw_res
                            if isinstance(item, dict) and item.get("type") == "text"
                        )
                    else:
                        res_text = "" if raw_res is None else str(raw_res)
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(block.get("tool_use_id") or ""),
                            "content": res_text,
                        }
                    )
                elif kind == "text":
                    text_parts.append(str(block.get("text") or ""))
            if text_parts:
                out.append({"role": "user", "content": "\n".join(text_parts)})
    return out


def _to_openai_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
            },
        }
        for tool in tools
    ]


def _to_openai_tool_choice(tool_choice: dict[str, Any] | None) -> str | None:
    if not tool_choice:
        return None
    kind = tool_choice.get("type")
    if kind == "none":
        return "none"
    if kind == "any":
        return "required"
    return "auto"


def _translate_error(exc: Exception, label: str) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, openai.AuthenticationError):
        return LLMAuthError(f"{label} authentication failed: {exc}")
    if isinstance(exc, openai.NotFoundError):
        return LLMNotFoundError(str(exc))
    if isinstance(exc, openai.APITimeoutError):
        return LLMTimeoutError(str(exc))
    if isinstance(exc, openai.APIConnectionError):
        return LLMConnectionError(str(exc))
    if isinstance(exc, openai.BadRequestError):
        msg = str(exc)
        lower = msg.lower()
        if (
            "context_length_exceeded" in lower
            or "maximum context length" in lower
            or "prompt is too long" in lower
            or "too many tokens" in lower
        ):
            return LLMPromptTooLongError(msg)
        if "max_tokens" in lower or "max_completion_tokens" in lower:
            match = _MAX_TOKENS_HINT.search(msg)
            allowed = int(match.group(1) or match.group(2)) if match else None
            return LLMTokenLimitError(msg, max_allowed=allowed)
        return LLMBadRequestError(msg)
    if isinstance(exc, openai.OpenAIError):
        return LLMError(f"{label} returned an error: {exc}")
    return LLMError(str(exc))


def _map_finish_reason(reason: str | None, has_tool_use: bool) -> str | None:
    if has_tool_use or reason == "tool_calls":
        return "tool_use"
    if reason == "length":
        return "max_tokens"
    if reason is not None:
        return "end_turn"
    return None


def _default_headers(provider_id: ProviderId) -> dict[str, str] | None:
    if provider_id == "openrouter":
        return {"X-Title": "AI Agent Wrapper"}
    return None


class _OpenAISyncMessages:
    def __init__(
        self,
        *,
        provider_id: ProviderId,
        label: str,
        env_var: str | None,
        requires_api_key: bool,
        api_key: str | None,
        base_url: str | None,
    ) -> None:
        self._provider_id = provider_id
        self._label = label
        self._env_var = env_var
        self._requires_api_key = requires_api_key
        self._api_key = api_key
        self._base_url = base_url

    def _client(self) -> openai.OpenAI:
        if self._requires_api_key and not self._api_key:
            hint = f"Add {self._env_var}=... to backend/.env" if self._env_var else "Configure an API key"
            raise LLMAuthError(f"{self._env_var or 'API key'} is not set. {hint} to use {self._label}.")
        if self._provider_id == "openai_compatible" and not self._base_url:
            raise LLMBadRequestError(
                "Base URL is required for OpenAI-Compatible providers. Set it in Settings or LLM_BASE_URL."
            )
        return openai.OpenAI(
            api_key=self._api_key or "not-required",
            base_url=self._base_url,
            default_headers=_default_headers(self._provider_id),
        )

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
        oai_messages = _to_openai_messages(system, messages)
        capped = min(max_tokens, OPENAI_DEFAULT_MAX_OUTPUT_TOKENS)

        # Attempt 1: native structured outputs (`chat.completions.parse`).
        try:
            completion = client.chat.completions.parse(
                model=model,
                messages=oai_messages,  # type: ignore[arg-type]
                response_format=output_format,
                max_completion_tokens=capped,
            )
            parsed = completion.choices[0].message.parsed if completion.choices else None
            if isinstance(parsed, output_format):
                return ParsedResponse(parsed_output=parsed)
        except (openai.AuthenticationError, openai.NotFoundError, openai.APITimeoutError, openai.APIConnectionError) as exc:
            raise _translate_error(exc, self._label) from exc
        except Exception as exc:  # noqa: BLE001
            # Many OpenRouter / Ollama / OpenAI-compatible servers don't support
            # OpenAI's strict `json_schema` mode or `max_completion_tokens`.
            # Fall back to JSON mode + schema instructions.
            if isinstance(exc, openai.BadRequestError) and "model" in str(exc).lower() and "not" in str(exc).lower():
                raise _translate_error(exc, self._label) from exc

        # Attempt 2: JSON object mode with schema in system message.
        schema_json = json.dumps(output_format.model_json_schema())
        augmented_system = (
            f"{system}\n\nRespond ONLY with a single valid JSON object matching this JSON Schema:\n{schema_json}"
        )
        fallback_messages = _to_openai_messages(augmented_system, messages)
        try:
            try:
                completion = client.chat.completions.create(
                    model=model,
                    messages=fallback_messages,  # type: ignore[arg-type]
                    response_format={"type": "json_object"},
                    max_tokens=capped,
                )
            except openai.BadRequestError as exc:
                if "response_format" not in str(exc).lower():
                    raise
                completion = client.chat.completions.create(
                    model=model,
                    messages=fallback_messages,  # type: ignore[arg-type]
                    max_tokens=capped,
                )
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc, self._label) from exc

        raw_text = (completion.choices[0].message.content if completion.choices else None) or ""
        if not raw_text.strip():
            return ParsedResponse(parsed_output=None)
        try:
            validated = output_format.model_validate_json(_strip_json_fences(raw_text))
        except ValidationError:
            raise
        return ParsedResponse(parsed_output=validated)


class OpenAISyncClient:
    def __init__(self, **kwargs: Any) -> None:
        self.messages = _OpenAISyncMessages(**kwargs)


class _OpenAIStream:
    """Async context manager translating OpenAI streaming chunks into the
    normalized events consumed by `engine.agent_call`."""

    def __init__(self, client: openai.AsyncOpenAI, label: str, request: dict[str, Any]) -> None:
        self._client = client
        self._label = label
        self._request = request
        self._raw_stream: Any = None
        self._usage = Usage()
        self._started = False
        self._text_parts: list[str] = []
        self._thinking_parts: list[str] = []
        self._tool_acc: dict[int, dict[str, str]] = {}
        self._finish_reason: str | None = None

    def _build_kwargs(self, *, use_max_completion_tokens: bool, include_usage: bool) -> dict[str, Any]:
        req = self._request
        capped = min(int(req.get("max_tokens") or OPENAI_DEFAULT_MAX_OUTPUT_TOKENS), OPENAI_DEFAULT_MAX_OUTPUT_TOKENS)
        kwargs: dict[str, Any] = {
            "model": req["model"],
            "messages": _to_openai_messages(req.get("system"), req["messages"]),
            "stream": True,
        }
        if use_max_completion_tokens:
            kwargs["max_completion_tokens"] = capped
        else:
            kwargs["max_tokens"] = capped
        if include_usage:
            kwargs["stream_options"] = {"include_usage": True}
        tools = _to_openai_tools(req.get("tools"))
        if tools:
            kwargs["tools"] = tools
            choice = _to_openai_tool_choice(req.get("tool_choice"))
            if choice:
                kwargs["tool_choice"] = choice
        if req.get("timeout"):
            kwargs["timeout"] = req["timeout"]
        return kwargs

    async def __aenter__(self) -> "_OpenAIStream":
        use_mct = True
        include_usage = True
        for _ in range(3):
            try:
                self._raw_stream = await self._client.chat.completions.create(
                    **self._build_kwargs(use_max_completion_tokens=use_mct, include_usage=include_usage)
                )
                return self
            except openai.BadRequestError as exc:
                lower = str(exc).lower()
                if use_mct and "max_completion_tokens" in lower:
                    use_mct = False
                    continue
                if include_usage and "stream_options" in lower:
                    include_usage = False
                    continue
                raise _translate_error(exc, self._label) from exc
            except Exception as exc:  # noqa: BLE001
                raise _translate_error(exc, self._label) from exc
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        close = getattr(self._raw_stream, "close", None)
        if callable(close):
            try:
                await close()
            except Exception:  # noqa: BLE001
                pass

    def _tool_blocks(self) -> list[ToolUseBlock]:
        blocks: list[ToolUseBlock] = []
        for idx in sorted(self._tool_acc):
            entry = self._tool_acc[idx]
            raw_args = entry.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    parsed_args = {"value": parsed_args}
            except json.JSONDecodeError:
                parsed_args = {}
            blocks.append(
                ToolUseBlock(
                    id=entry.get("id") or f"call_{idx}",
                    name=entry.get("name") or "",
                    input=parsed_args,
                )
            )
        return blocks

    def _snapshot(self, *, final: bool) -> NormalizedMessage:
        blocks: list[Any] = []
        if self._thinking_parts:
            blocks.append(ThinkingBlock(thinking="".join(self._thinking_parts)))
        if self._text_parts:
            blocks.append(TextBlock(text="".join(self._text_parts)))
        tool_blocks = self._tool_blocks()
        blocks.extend(tool_blocks)
        stop_reason = _map_finish_reason(self._finish_reason, bool(tool_blocks)) if final else None
        return NormalizedMessage(
            content=blocks,
            usage=Usage(input_tokens=self._usage.input_tokens, output_tokens=self._usage.output_tokens),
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
                if not self._started:
                    self._started = True
                    yield StreamEvent(type="message_start", message=NormalizedMessage(usage=self._usage))

                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    self._usage = Usage(
                        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                    )
                    yield StreamEvent(type="message_delta", usage=self._usage)

                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                if getattr(choice, "finish_reason", None) is not None:
                    self._finish_reason = choice.finish_reason
                delta = getattr(choice, "delta", None)
                if delta is None:
                    continue

                reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                if isinstance(reasoning, str) and reasoning:
                    self._thinking_parts.append(reasoning)
                    yield StreamEvent(type="content_block_delta", delta=ThinkingDelta(thinking=reasoning))

                text = getattr(delta, "content", None)
                if isinstance(text, str) and text:
                    self._text_parts.append(text)
                    yield StreamEvent(type="content_block_delta", delta=TextDelta(text=text))

                tool_calls = getattr(delta, "tool_calls", None) or []
                for tc in tool_calls:
                    idx = int(getattr(tc, "index", 0) or 0)
                    slot = self._tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(tc, "id", None):
                        slot["id"] = tc.id
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += fn.arguments
                            yield StreamEvent(
                                type="content_block_delta",
                                delta=InputJsonDelta(partial_json=fn.arguments),
                            )
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc, self._label) from exc

        if not any_chunk:
            raise AssertionError(f"{self._label} returned an empty stream")
        yield StreamEvent(type="content_block_stop")


class _OpenAIAsyncMessages:
    def __init__(self, client: openai.AsyncOpenAI, label: str) -> None:
        self._client = client
        self._label = label

    def stream(self, **request: Any) -> _OpenAIStream:
        return _OpenAIStream(self._client, self._label, request)


class OpenAIAsyncClient:
    def __init__(
        self,
        *,
        provider_id: ProviderId,
        label: str,
        env_var: str | None,
        requires_api_key: bool,
        api_key: str | None,
        base_url: str | None,
    ) -> None:
        self._provider_id = provider_id
        self._label = label
        self._env_var = env_var
        self._requires_api_key = requires_api_key
        self._api_key = api_key
        self._base_url = base_url
        self._client: openai.AsyncOpenAI | None = None
        self.messages: _OpenAIAsyncMessages | None = None

    async def __aenter__(self) -> "OpenAIAsyncClient":
        if self._requires_api_key and not self._api_key:
            hint = f"Add {self._env_var}=... to backend/.env" if self._env_var else "Configure an API key"
            raise LLMAuthError(f"{self._env_var or 'API key'} is not set. {hint} to use {self._label}.")
        if self._provider_id == "openai_compatible" and not self._base_url:
            raise LLMBadRequestError(
                "Base URL is required for OpenAI-Compatible providers. Set it in Settings or LLM_BASE_URL."
            )
        self._client = openai.AsyncOpenAI(
            api_key=self._api_key or "not-required",
            base_url=self._base_url,
            default_headers=_default_headers(self._provider_id),
        )
        self.messages = _OpenAIAsyncMessages(self._client, self._label)
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


class OpenAICompatibleProvider(LLMProvider):
    """Configurable OpenAI / OpenAI-compatible provider preset."""

    def __init__(
        self,
        *,
        id: ProviderId,
        label: str,
        env_var: str | None,
        requires_api_key: bool,
        default_model: str,
        default_base_url: str | None = None,
        supports_base_url: bool = True,
        suggested_models: tuple[ModelOption, ...] = (),
    ) -> None:
        self.id = id
        self.label = label
        self.env_var = env_var
        self.requires_api_key = requires_api_key
        self.default_model = default_model
        self.default_base_url = default_base_url
        self.supports_base_url = supports_base_url
        self.suggested_models = suggested_models

    def create_sync_client(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> OpenAISyncClient:
        return OpenAISyncClient(
            provider_id=self.id,
            label=self.label,
            env_var=self.env_var,
            requires_api_key=self.requires_api_key,
            api_key=self.resolve_api_key(env),
            base_url=self.resolve_base_url(base_url, env),
        )

    def create_async_client_factory(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> Callable[[], OpenAIAsyncClient]:
        api_key = self.resolve_api_key(env)
        resolved_url = self.resolve_base_url(base_url, env)
        return lambda: OpenAIAsyncClient(
            provider_id=self.id,
            label=self.label,
            env_var=self.env_var,
            requires_api_key=self.requires_api_key,
            api_key=api_key,
            base_url=resolved_url,
        )

    def ping(
        self,
        *,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        key = (api_key or "").strip() or self.resolve_api_key(env)
        if self.requires_api_key and not key:
            hint = f"Paste your key in Settings or add {self.env_var}=... to backend/.env." if self.env_var else "Configure an API key."
            raise LLMAuthError(f"{self.env_var or 'API key'} is not set. {hint}")
        resolved_url = self.resolve_base_url(base_url, env)
        if self.id == "openai_compatible" and not resolved_url:
            raise LLMBadRequestError("Base URL is required for OpenAI-Compatible providers.")
        client = openai.OpenAI(
            api_key=key or "not-required",
            base_url=resolved_url,
            default_headers=_default_headers(self.id),
            timeout=20.0,
        )
        try:
            try:
                client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    max_completion_tokens=16,
                )
            except openai.BadRequestError as exc:
                if "max_completion_tokens" not in str(exc).lower():
                    raise
                client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    max_tokens=16,
                )
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc, self.label) from exc
