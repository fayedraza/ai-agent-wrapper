"""Secret-file detection shared by the Meta-Planner's context read
(`decompose.py`, which never sends these files to Claude) and the Pre-Flight
checklist (`preflight.py`, which flags them as sensitive).

Matching is case-insensitive, so `.ENV` or `KEY.PEM` are caught even on a
case-sensitive filesystem.
"""

from __future__ import annotations

import fnmatch
from pathlib import PurePath

# Filenames that commonly hold secrets, matched against the filename only.
SECRET_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "*.p12",
    "*credentials*.json",
    ".npmrc",
    ".netrc",
)

# Directories whose contents are secret material regardless of filename.
SECRET_DIR_NAMES = frozenset({".ssh", ".aws", ".gnupg"})


def is_secret_file(name: str) -> bool:
    """True when a bare filename matches a secret-file pattern."""
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in SECRET_FILE_PATTERNS)


# Templates people commit on purpose: names without values.
_TEMPLATE_ENDINGS = (".example", ".sample", ".template", ".dist")


def is_template(path: str | PurePath) -> bool:
    """`.env.example` and the like. What is in it still counts."""
    return PurePath(path).name.lower().endswith(_TEMPLATE_ENDINGS)


def is_secret_path(path: str | PurePath) -> bool:
    """True when the filename matches a secret-file pattern or any directory
    segment is a known secret directory (e.g. `.ssh/config`)."""
    pure = PurePath(path)
    if is_secret_file(pure.name):
        return True
    return any(part.lower() in SECRET_DIR_NAMES for part in pure.parts[:-1])
