"""Pluggable LLM provider interface.

To add a new AI provider, subclass `LLMProvider` and register an instance in
`backend/llm/registry.py`. Every provider exposes:
- a sync client with `.messages.parse(...)` for structured outputs
- an async client factory whose clients support `async with client.messages.stream(**req)`
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from brain.claude_model import ResolvedModel

from . import key_store
from .types import KeySource, ModelOption, ProviderId, ProviderInfo


class LLMProvider(ABC):
    """Base class for a pluggable AI model provider."""

    id: ProviderId
    label: str
    env_var: str | None = None
    alt_env_vars: tuple[str, ...] = ()
    requires_api_key: bool = True
    default_model: str = ""
    default_base_url: str | None = None
    supports_base_url: bool = False
    suggested_models: tuple[ModelOption, ...] = ()

    def _resolve_key_with_source(
        self, env: Mapping[str, str] | None = None
    ) -> tuple[str | None, KeySource]:
        if env is None:
            saved = key_store.get_key(self.id)
            if saved:
                return saved, "ui"
        source = os.environ if env is None else env
        names = ([self.env_var] if self.env_var else []) + list(self.alt_env_vars)
        for name in names:
            value = (source.get(name) or "").strip()
            if value:
                return value, "env"
        return None, "none"

    def resolve_api_key(self, env: Mapping[str, str] | None = None) -> str | None:
        key, _source = self._resolve_key_with_source(env)
        return key

    def is_configured(self, env: Mapping[str, str] | None = None) -> bool:
        if not self.requires_api_key:
            return True
        return self.resolve_api_key(env) is not None

    def resolve_base_url(
        self, configured_base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> str | None:
        if configured_base_url and configured_base_url.strip():
            return configured_base_url.strip()
        source = os.environ if env is None else env
        env_url = (source.get("LLM_BASE_URL") or "").strip()
        if env_url:
            return env_url
        return self.default_base_url

    def resolve_model(
        self,
        configured_model: str | None,
        claude_dir: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> ResolvedModel:
        if configured_model and configured_model.strip():
            return ResolvedModel(
                configured_model.strip(),
                f"App Settings ({self.label})",
                provider=self.id,
            )
        source = os.environ if env is None else env
        env_model = (source.get("LLM_MODEL") or "").strip()
        if env_model:
            return ResolvedModel(env_model, "the LLM_MODEL environment variable", provider=self.id)
        return ResolvedModel(
            self.default_model,
            f"the default for {self.label}",
            provider=self.id,
        )

    def info(self, env: Mapping[str, str] | None = None) -> ProviderInfo:
        key, source = self._resolve_key_with_source(env)
        return ProviderInfo(
            id=self.id,
            label=self.label,
            env_var=self.env_var,
            alt_env_vars=list(self.alt_env_vars),
            configured=True if not self.requires_api_key else key is not None,
            key_source=source,
            key_hint=key_store.mask_key(key) if source == "ui" else None,
            requires_api_key=self.requires_api_key,
            default_model=self.default_model,
            default_base_url=self.default_base_url,
            supports_base_url=self.supports_base_url,
            suggested_models=list(self.suggested_models),
        )

    @abstractmethod
    def ping(
        self,
        *,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Make a tiny live request to verify credentials and model access.
        Raises `LLMError` on failure."""

    @abstractmethod
    def create_sync_client(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> Any:
        """Return a sync client exposing `.messages.parse(...)`."""

    @abstractmethod
    def create_async_client_factory(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> Callable[[], Any]:
        """Return a zero-arg factory producing async context-managed clients
        exposing `.messages.stream(**request)`."""
