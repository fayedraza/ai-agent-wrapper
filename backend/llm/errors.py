"""Provider-neutral LLM exception hierarchy.

Every provider adapter translates its SDK-specific errors into these classes
so the planner, settings router, custom MCP builder, and run engine can handle
errors uniformly across Gemini, Claude, OpenAI, OpenRouter, Ollama, and any
future provider.
"""

from __future__ import annotations


class LLMError(Exception):
    """Base error for any LLM provider failure."""


class LLMAuthError(LLMError):
    """Missing or rejected credentials for the active provider."""


class LLMBadRequestError(LLMError):
    """The provider rejected the request parameters (400 / invalid argument)."""


class LLMNotFoundError(LLMError):
    """The requested model or endpoint was not found (404)."""


class LLMPromptTooLongError(LLMBadRequestError):
    """The conversation exceeded the model's context window."""


class LLMTokenLimitError(LLMBadRequestError):
    """The requested max_tokens exceeded the model's output token limit."""

    def __init__(self, message: str, max_allowed: int | None = None) -> None:
        super().__init__(message)
        self.max_allowed = max_allowed


class LLMThinkingUnsupportedError(LLMBadRequestError):
    """The requested model does not support the thinking/reasoning parameter."""


class LLMTimeoutError(LLMError):
    """The provider did not finish within the timeout."""


class LLMConnectionError(LLMError):
    """The connection to the provider failed or dropped mid-stream."""
