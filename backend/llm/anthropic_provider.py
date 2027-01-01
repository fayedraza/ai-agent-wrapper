"""Anthropic Claude provider adapter.

Uses the native `anthropic` SDK directly so all existing Claude features
(adaptive thinking, prompt caching, structured outputs, and MCP tool loops)
behave identically to before.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import anthropic

from brain.claude_model import DEFAULT_MODEL, ResolvedModel, resolve_model_with_source

from .base import LLMProvider
from .errors import LLMAuthError, LLMBadRequestError, LLMError, LLMNotFoundError
from .types import ModelOption


class AnthropicProvider(LLMProvider):
    id = "anthropic"
    label = "Anthropic Claude"
    env_var = "ANTHROPIC_API_KEY"
    requires_api_key = True
    default_model = DEFAULT_MODEL
    supports_base_url = True
    suggested_models = (
        ModelOption(id="claude-opus-5-5", label="Claude Opus 5.5"),
        ModelOption(id="claude-sonnet-5-5", label="Claude Sonnet 5.5"),
        ModelOption(id="claude-haiku-5-5", label="Claude Haiku 5.5"),
        ModelOption(id="claude-opus-4-6", label="Claude Opus 4.6"),
        ModelOption(id="claude-sonnet-4-6", label="Claude Sonnet 4.6"),
    )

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
        if claude_dir is not None:
            resolved = resolve_model_with_source(claude_dir, env=source)
            return ResolvedModel(resolved.model, resolved.source, provider=self.id)
        return ResolvedModel(self.default_model, "the default (no model configured)", provider=self.id)

    def create_sync_client(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> anthropic.Anthropic:
        kwargs: dict[str, Any] = {}
        api_key = self.resolve_api_key(env)
        if api_key is not None:
            kwargs["api_key"] = api_key
        resolved_url = self.resolve_base_url(base_url, env)
        if resolved_url:
            kwargs["base_url"] = resolved_url
        return anthropic.Anthropic(**kwargs)

    def create_async_client_factory(
        self, *, base_url: str | None = None, env: Mapping[str, str] | None = None
    ) -> Callable[[], anthropic.AsyncAnthropic]:
        kwargs: dict[str, Any] = {}
        api_key = self.resolve_api_key(env)
        if api_key is not None:
            kwargs["api_key"] = api_key
        resolved_url = self.resolve_base_url(base_url, env)
        if resolved_url:
            kwargs["base_url"] = resolved_url
        if not kwargs:
            return anthropic.AsyncAnthropic
        return lambda: anthropic.AsyncAnthropic(**kwargs)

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
                "ANTHROPIC_API_KEY is not set. Paste your key in Settings or add it to backend/.env."
            )
        kwargs: dict[str, Any] = {"api_key": key, "timeout": 20.0}
        resolved_url = self.resolve_base_url(base_url, env)
        if resolved_url:
            kwargs["base_url"] = resolved_url
        client = anthropic.Anthropic(**kwargs)
        try:
            client.messages.create(
                model=model,
                max_tokens=16,
                messages=[{"role": "user", "content": "Reply with OK."}],
            )
        except anthropic.AuthenticationError as exc:
            raise LLMAuthError(f"Anthropic Claude authentication failed: {exc}") from exc
        except anthropic.NotFoundError as exc:
            raise LLMNotFoundError(str(exc)) from exc
        except anthropic.BadRequestError as exc:
            raise LLMBadRequestError(str(exc)) from exc
        except (anthropic.AnthropicError, TypeError) as exc:
            raise LLMError(str(exc)) from exc
