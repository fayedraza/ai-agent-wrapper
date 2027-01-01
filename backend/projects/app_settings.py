"""The app's own settings, kept in `~/.ai-agent-wrapper/settings.json`
(Story 4.3a): whether planning may search the public MCP Registry for a
missing capability (on by default, developer decision 2026-12-21), and
(Story 4.4) whether it may build custom MCP servers (on by default).

Written atomically (a temporary file moved into place) under a lock shared
by every process, as `projects.json` is (`store.py`). A damaged file is
moved aside to `settings.json.bad` and the defaults are used.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = frozenset(
    {"gemini", "anthropic", "openai", "openrouter", "ollama", "openai_compatible"}
)


class AppSettingsError(Exception):
    """The settings could not be saved."""


class AppSettings(BaseModel):
    # Search the official MCP Registry when no server of your own fits.
    registry_search: bool = True
    # Story 4.4: build a custom MCP server (FastMCP, from a tool spec the AI
    # writes) when a service has no official one, or one of yours falls
    # short.
    build_custom_servers: bool = True
    # Active AI provider & model overrides. None means auto-detect / default.
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None

    @field_validator("llm_provider", "llm_model", "llm_base_url", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("llm_provider")
    @classmethod
    def _valid_provider(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lower = value.lower()
        if lower not in SUPPORTED_PROVIDERS:
            valid = ", ".join(sorted(SUPPORTED_PROVIDERS))
            raise ValueError(f"Unknown LLM provider {value!r}; expected one of: {valid}")
        return lower


def settings_path() -> Path:
    # Read per call: tests point HOME somewhere else.
    return Path.home() / ".ai-agent-wrapper" / "settings.json"


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    lock_path = settings_path().with_name("settings.json.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read() -> AppSettings:
    path = settings_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return AppSettings()
    except OSError as exc:
        logger.warning("could not read %s: %s", path, exc)
        return AppSettings()
    try:
        return AppSettings.model_validate_json(raw)
    except (ValueError, ValidationError):
        try:
            os.replace(path, path.with_name("settings.json.bad"))
            logger.warning("%s was damaged; moved it to settings.json.bad", path)
        except OSError as exc:
            logger.warning("%s is damaged and could not be moved aside: %s", path, exc)
        return AppSettings()


def load() -> AppSettings:
    if not settings_path().parent.exists():
        return AppSettings()
    try:
        with _locked():
            return _read()
    except OSError as exc:
        logger.warning("could not lock the settings file: %s", exc)
        return AppSettings()


def _save(data: AppSettings) -> None:
    path = settings_path()
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(data.model_dump(), indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save(data: AppSettings) -> AppSettings:
    try:
        with _locked():
            _save(data)
            return data
    except OSError as exc:
        raise AppSettingsError(f"The settings could not be saved: {exc.strerror or exc}.") from exc


def update(changes: dict) -> AppSettings:
    """Story 4.4: save `changes` over the saved settings (others kept)."""
    try:
        with _locked():
            data = _read().model_copy(update=changes)
            data = AppSettings.model_validate(data.model_dump())
            _save(data)
            return data
    except OSError as exc:
        raise AppSettingsError(f"The settings could not be saved: {exc.strerror or exc}.") from exc
