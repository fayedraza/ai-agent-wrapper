"""Local, user-private API key storage for AI providers.

Keys entered in the Settings UI are saved in `~/.ai-agent-wrapper/provider-keys.json`
with `0600` (owner read/write only) permissions, written atomically under a file
lock. Keys take effect immediately without restarting the backend, are never
committed to any project repository, and are never returned in full by the API.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import stat
import uuid
from collections.abc import Iterator
from pathlib import Path

from projects.app_settings import SUPPORTED_PROVIDERS

logger = logging.getLogger(__name__)


class KeyStoreError(Exception):
    """Raised when provider keys cannot be saved."""


def keys_path() -> Path:
    # Resolved per call so tests isolating HOME never touch the real file.
    return Path.home() / ".ai-agent-wrapper" / "provider-keys.json"


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    lock_path = keys_path().with_name("provider-keys.json.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_unlocked() -> dict[str, str]:
    path = keys_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("could not read %s: %s", path, exc)
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k).strip().lower(): str(v).strip()
        for k, v in data.items()
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }


def _write_unlocked(data: dict[str, str]) -> None:
    path = keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_keys() -> dict[str, str]:
    if not keys_path().exists():
        return {}
    try:
        with _locked():
            return _read_unlocked()
    except OSError as exc:
        logger.warning("could not load provider keys: %s", exc)
        return {}


def get_key(provider_id: str) -> str | None:
    key = load_keys().get(provider_id.strip().lower())
    return key if key else None


def set_key(provider_id: str, api_key: str) -> None:
    pid = provider_id.strip().lower()
    if pid not in SUPPORTED_PROVIDERS:
        valid = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ValueError(f"Unknown LLM provider {provider_id!r}; expected one of: {valid}")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key must not be empty.")
    try:
        with _locked():
            data = _read_unlocked()
            data[pid] = cleaned
            _write_unlocked(data)
    except OSError as exc:
        raise KeyStoreError(f"Could not save API key: {exc.strerror or exc}.") from exc


def delete_key(provider_id: str) -> None:
    pid = provider_id.strip().lower()
    if pid not in SUPPORTED_PROVIDERS:
        valid = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ValueError(f"Unknown LLM provider {provider_id!r}; expected one of: {valid}")
    if not keys_path().exists():
        return
    try:
        with _locked():
            data = _read_unlocked()
            if pid in data:
                del data[pid]
                _write_unlocked(data)
    except OSError as exc:
        raise KeyStoreError(f"Could not remove API key: {exc.strerror or exc}.") from exc


def mask_key(api_key: str | None) -> str | None:
    """Return only a safe masked hint (last 4 characters), never the key itself."""
    if not api_key:
        return None
    cleaned = api_key.strip()
    if len(cleaned) < 8:
        return "••••"
    return f"••••{cleaned[-4:]}"
