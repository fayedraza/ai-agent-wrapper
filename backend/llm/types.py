"""Provider-neutral message, stream event, and metadata models.

The normalized shapes deliberately match the minimal surface `engine/agent_call.py`
and the structured-output callers already consume:
- `ParsedResponse.parsed_output`
- `NormalizedMessage(content, usage, stop_reason)`
- `TextBlock`, `ThinkingBlock`, `ToolUseBlock`
- Stream events: `message_start`, `content_block_delta`, `message_delta`, `content_block_stop`
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

ProviderId = Literal[
    "gemini",
    "anthropic",
    "openai",
    "openrouter",
    "ollama",
    "openai_compatible",
]


class ModelOption(BaseModel):
    """A suggested model shown in the Settings picker."""

    id: str
    label: str


KeySource = Literal["ui", "env", "none"]


class ProviderInfo(BaseModel):
    """Public metadata for one registered LLM provider (never includes secrets)."""

    id: ProviderId
    label: str
    env_var: str | None = None
    alt_env_vars: list[str] = Field(default_factory=list)
    configured: bool
    key_source: KeySource = "none"
    key_hint: str | None = None
    requires_api_key: bool = True
    default_model: str
    default_base_url: str | None = None
    supports_base_url: bool = False
    suggested_models: list[ModelOption] = Field(default_factory=list)


class ProviderTestResult(BaseModel):
    """Result of `POST /api/llm/providers/test`."""

    ok: bool
    provider: ProviderId
    model: str
    latency_ms: int | None = None
    message: str


class ProvidersStatus(BaseModel):
    """Returned by `GET /api/llm/providers` for the Settings drawer."""

    active_provider: ProviderId
    active_model: str
    active_base_url: str | None = None
    model_source: str
    providers: list[ProviderInfo]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class TextBlock:
    text: str
    type: str = "text"
    thought_signature: str | None = None

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "text", "text": self.text}
        if self.thought_signature:
            out["thought_signature"] = self.thought_signature
        return out


@dataclass
class ThinkingBlock:
    thinking: str
    signature: str = ""
    type: str = "thinking"

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "thinking", "thinking": self.thinking}
        if self.signature:
            out["signature"] = self.signature
        return out


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: dict[str, Any]
    type: str = "tool_use"
    thought_signature: str | None = None

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": "tool_use",
            "id": self.id,
            "name": self.name,
            "input": self.input,
        }
        if self.thought_signature:
            out["thought_signature"] = self.thought_signature
        return out


@dataclass
class NormalizedMessage:
    content: list[Any] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: str | None = None


@dataclass
class ParsedResponse:
    parsed_output: Any


@dataclass
class TextDelta:
    text: str
    type: str = "text_delta"


@dataclass
class ThinkingDelta:
    thinking: str
    type: str = "thinking_delta"


@dataclass
class InputJsonDelta:
    partial_json: str
    type: str = "input_json_delta"


@dataclass
class StreamEvent:
    type: str
    message: NormalizedMessage | None = None
    delta: Any = None
    usage: Usage | None = None
