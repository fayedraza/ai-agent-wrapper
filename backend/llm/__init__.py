"""Pluggable LLM provider layer supporting Gemini, Claude, OpenAI, OpenRouter,
Ollama, and any OpenAI-compatible server."""

from . import key_store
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
from .registry import (
    active_provider_id,
    create_async_client_factory,
    create_sync_client,
    get_provider,
    list_providers,
    provider_label,
    providers_status,
    register_provider,
    resolve_active_model,
    test_provider_connection,
)
from .types import KeySource, ModelOption, ProviderId, ProviderInfo, ProvidersStatus, ProviderTestResult

__all__ = [
    "KeySource",
    "LLMAuthError",
    "LLMBadRequestError",
    "LLMConnectionError",
    "LLMError",
    "LLMNotFoundError",
    "LLMPromptTooLongError",
    "LLMProvider",
    "LLMThinkingUnsupportedError",
    "LLMTimeoutError",
    "LLMTokenLimitError",
    "ModelOption",
    "ProviderId",
    "ProviderInfo",
    "ProviderTestResult",
    "ProvidersStatus",
    "active_provider_id",
    "create_async_client_factory",
    "create_sync_client",
    "get_provider",
    "key_store",
    "list_providers",
    "provider_label",
    "providers_status",
    "register_provider",
    "resolve_active_model",
    "test_provider_connection",
]
