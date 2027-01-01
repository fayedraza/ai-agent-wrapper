"""Pluggable provider registry and active provider/model resolution."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from brain.claude_model import ResolvedModel
from projects import app_settings
from projects.app_settings import AppSettings

from .anthropic_provider import AnthropicProvider
from .base import LLMProvider
from .errors import LLMError
from .gemini_provider import GeminiProvider
from .openai_provider import OpenAICompatibleProvider
from .types import ModelOption, ProviderId, ProviderInfo, ProvidersStatus, ProviderTestResult

_PROVIDERS: dict[str, LLMProvider] = {}


def register_provider(provider: LLMProvider) -> None:
    _PROVIDERS[provider.id] = provider


def _register_defaults() -> None:
    register_provider(GeminiProvider())
    register_provider(AnthropicProvider())
    register_provider(
        OpenAICompatibleProvider(
            id="openai",
            label="OpenAI",
            env_var="OPENAI_API_KEY",
            requires_api_key=True,
            default_model="gpt-5.2",
            supports_base_url=True,
            suggested_models=(
                ModelOption(id="gpt-5.2", label="GPT-5.2"),
                ModelOption(id="gpt-5", label="GPT-5"),
                ModelOption(id="gpt-5-mini", label="GPT-5 Mini"),
                ModelOption(id="o3", label="o3"),
                ModelOption(id="gpt-4.1", label="GPT-4.1"),
            ),
        )
    )
    register_provider(
        OpenAICompatibleProvider(
            id="openrouter",
            label="OpenRouter",
            env_var="OPENROUTER_API_KEY",
            requires_api_key=True,
            default_model="google/gemini-2.5-pro",
            default_base_url="https://openrouter.ai/api/v1",
            supports_base_url=True,
            suggested_models=(
                ModelOption(id="google/gemini-2.5-pro", label="Gemini 2.5 Pro (OpenRouter)"),
                ModelOption(id="anthropic/claude-sonnet-4.5", label="Claude Sonnet 4.5 (OpenRouter)"),
                ModelOption(id="openai/gpt-5", label="GPT-5 (OpenRouter)"),
                ModelOption(id="deepseek/deepseek-r1", label="DeepSeek R1 (OpenRouter)"),
            ),
        )
    )
    register_provider(
        OpenAICompatibleProvider(
            id="ollama",
            label="Ollama (Local)",
            env_var="OLLAMA_API_KEY",
            requires_api_key=False,
            default_model="qwen3:32b",
            default_base_url="http://localhost:11434/v1",
            supports_base_url=True,
            suggested_models=(
                ModelOption(id="qwen3:32b", label="Qwen 3 32B"),
                ModelOption(id="llama3.3", label="Llama 3.3"),
                ModelOption(id="deepseek-r1:32b", label="DeepSeek R1 32B"),
                ModelOption(id="gemma3:27b", label="Gemma 3 27B"),
            ),
        )
    )
    register_provider(
        OpenAICompatibleProvider(
            id="openai_compatible",
            label="OpenAI-Compatible",
            env_var="OPENAI_COMPATIBLE_API_KEY",
            requires_api_key=False,
            default_model="",
            default_base_url=None,
            supports_base_url=True,
            suggested_models=(),
        )
    )


_register_defaults()


def list_providers() -> list[LLMProvider]:
    return list(_PROVIDERS.values())


def get_provider(provider_id: str) -> LLMProvider:
    key = provider_id.strip().lower()
    if key not in _PROVIDERS:
        valid = ", ".join(sorted(_PROVIDERS))
        raise ValueError(f"Unknown LLM provider {provider_id!r}. Supported providers: {valid}.")
    return _PROVIDERS[key]


def provider_label(provider_id: str) -> str:
    provider = _PROVIDERS.get(provider_id.strip().lower())
    return provider.label if provider is not None else provider_id


def active_provider_id(
    settings: AppSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> ProviderId:
    """Resolve the active provider:
    1. Explicit `llm_provider` saved in App Settings
    2. `LLM_PROVIDER` environment variable
    3. Auto-detect from configured API keys (Anthropic -> Gemini -> OpenAI -> OpenRouter)
    4. Default `"anthropic"` (preserves existing behavior when nothing is configured)
    """
    cfg = app_settings.load() if settings is None else settings
    if cfg.llm_provider and cfg.llm_provider.strip().lower() in _PROVIDERS:
        return cfg.llm_provider.strip().lower()  # type: ignore[return-value]

    source = os.environ if env is None else env
    from_env = (source.get("LLM_PROVIDER") or "").strip().lower()
    if from_env and from_env in _PROVIDERS:
        return from_env  # type: ignore[return-value]

    # Auto-detect when no provider was explicitly chosen.
    for candidate in ("anthropic", "gemini", "openai", "openrouter"):
        provider = _PROVIDERS[candidate]
        if provider.resolve_api_key(source) is not None:
            return candidate  # type: ignore[return-value]

    return "anthropic"


def resolve_active_model(
    claude_dir: Path | None = None,
    *,
    settings: AppSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> ResolvedModel:
    cfg = app_settings.load() if settings is None else settings
    pid = active_provider_id(cfg, env)
    provider = get_provider(pid)
    return provider.resolve_model(cfg.llm_model, claude_dir=claude_dir, env=env)


def create_sync_client(
    *,
    settings: AppSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> Any:
    cfg = app_settings.load() if settings is None else settings
    provider = get_provider(active_provider_id(cfg, env))
    return provider.create_sync_client(base_url=cfg.llm_base_url, env=env)


def create_async_client_factory(
    *,
    settings: AppSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> Callable[[], Any]:
    cfg = app_settings.load() if settings is None else settings
    provider = get_provider(active_provider_id(cfg, env))
    return provider.create_async_client_factory(base_url=cfg.llm_base_url, env=env)


def providers_status(
    claude_dir: Path | None = None,
    *,
    settings: AppSettings | None = None,
    env: Mapping[str, str] | None = None,
) -> ProvidersStatus:
    cfg = app_settings.load() if settings is None else settings
    pid = active_provider_id(cfg, env)
    provider = get_provider(pid)
    resolved = provider.resolve_model(cfg.llm_model, claude_dir=claude_dir, env=env)
    return ProvidersStatus(
        active_provider=pid,
        active_model=resolved.model,
        active_base_url=provider.resolve_base_url(cfg.llm_base_url, env),
        model_source=resolved.source,
        providers=[p.info(env) for p in list_providers()],
    )


def test_provider_connection(
    provider_id: str,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ProviderTestResult:
    """Make a minimal live call to verify that credentials and model work."""
    provider = get_provider(provider_id)
    chosen_model = (model or "").strip() or provider.default_model
    if not chosen_model:
        return ProviderTestResult(
            ok=False,
            provider=provider.id,
            model="",
            message=f"Enter a model ID before testing {provider.label}.",
        )
    started = time.monotonic()
    try:
        provider.ping(model=chosen_model, base_url=base_url, api_key=api_key, env=env)
    except LLMError as exc:
        return ProviderTestResult(
            ok=False,
            provider=provider.id,
            model=chosen_model,
            message=str(exc),
        )
    elapsed_ms = max(1, round((time.monotonic() - started) * 1000))
    return ProviderTestResult(
        ok=True,
        provider=provider.id,
        model=chosen_model,
        latency_ms=elapsed_ms,
        message=f"Connected to {provider.label} ({chosen_model}) in {elapsed_ms} ms.",
    )
