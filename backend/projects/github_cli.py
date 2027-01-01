"""GitHub through the developer's own `gh` (Story 6.2): which account is
active, create a repo, open a pull request. The only place `gh` is run.

`gh` holds the sign-in. The app never reads, asks for, logs or shows a
token, and never switches accounts.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .git_ops import GitError, git_env, scrub

GH_TIMEOUT = 60
STATUS_TIMEOUT = 15

GH_MISSING = "To create a repo from here, install GitHub's command line tool (https://cli.github.com), then run `gh auth login`."
GH_SIGNED_OUT = "To create a repo from here, sign in to GitHub first: run `gh auth login` in your terminal."

REPO_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
# `✓ Logged in to github.com account NAME (keyring)`, or `as NAME` before 2.40.
_ACCOUNT = re.compile(r"Logged in to github\.com (?:account|as) (\S+)")
_ACTIVE = re.compile(r"Active account: (true|false)")
_EXISTING_PR = re.compile(r"already exists:?\s+(https://github\.com/\S+/pull/\d+)")
_TOKEN = re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+")


def _gh(*args: str, cwd: Path | None = None, timeout: float = GH_TIMEOUT) -> subprocess.CompletedProcess[str]:
    env = {**git_env(), "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    try:
        done = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            timeout=timeout,
            start_new_session=True,
        )
    except FileNotFoundError:
        raise GitError(GH_MISSING) from None
    except subprocess.TimeoutExpired:
        raise GitError(
            f"GitHub didn't answer within {int(timeout)} seconds. It may still have done it: check on github.com before you retry."
        ) from None
    except OSError as exc:
        raise GitError(f"gh could not be run: {exc.strerror or exc}.") from None
    done.stdout, done.stderr = (_TOKEN.sub("[hidden]", scrub(text)) for text in (done.stdout, done.stderr))
    return done


def accounts() -> tuple[str | None, int, str | None]:
    """`(active account, how many others, problem)`."""
    if shutil.which("gh") is None:
        return None, 0, GH_MISSING
    try:
        done = _gh("auth", "status", "--hostname", "github.com", timeout=STATUS_TIMEOUT)
    except GitError as exc:
        return None, 0, str(exc)
    # Older versions write it to stderr.
    text = f"{done.stdout}\n{done.stderr}"
    found = list(_ACCOUNT.finditer(text))
    active = None
    for index, match in enumerate(found):
        end = found[index + 1].start() if index + 1 < len(found) else len(text)
        flag = _ACTIVE.search(text, match.end(), end)
        if flag is None or flag.group(1) == "true":
            active = active or match.group(1)
    if active is None:
        return None, 0, GH_SIGNED_OUT
    return active, len(found) - 1, None


def clone_url(slug: str) -> str:
    """The address git should use, by the developer's own `gh` setting."""
    try:
        ssh = _gh("config", "get", "git_protocol", "--host", "github.com", timeout=STATUS_TIMEOUT).stdout.strip() == "ssh"
    except GitError:
        ssh = False
    return f"git@github.com:{slug}.git" if ssh else f"https://github.com/{slug}.git"


def repo_info(slug: str) -> tuple[bool | None, str | None]:
    """`(private, default branch)`, each None when it can't be told."""
    try:
        done = _gh("repo", "view", slug, "--json", "isPrivate,defaultBranchRef", timeout=STATUS_TIMEOUT)
        info = json.loads(done.stdout) if done.returncode == 0 else {}
    except (GitError, ValueError):
        return None, None
    private, branch = info.get("isPrivate"), (info.get("defaultBranchRef") or {}).get("name")
    return private if isinstance(private, bool) else None, branch or None


def open_pull_request(slug: str, branch: str) -> tuple[int, str, str] | None:
    """`(number, url, title)` of an open PR on `slug` for `branch`, or None."""
    if not slug or not branch:
        return None
    try:
        done = _gh(
            "pr",
            "list",
            "--repo",
            slug,
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "number,url,title",
            "--limit",
            "1",
            timeout=STATUS_TIMEOUT,
        )
        items = json.loads(done.stdout) if done.returncode == 0 else []
    except (GitError, ValueError):
        return None
    if not isinstance(items, list) or not items:
        return None
    first = items[0]
    if not isinstance(first, dict):
        return None
    number, url = first.get("number"), first.get("url")
    title = first.get("title") or ""
    if isinstance(number, int) and isinstance(url, str) and url.startswith("https://"):
        return number, url, str(title)
    return None


def create_repo(slug: str, *, private: bool) -> None:
    done = _gh("repo", "create", slug, "--private" if private else "--public")
    if done.returncode != 0:
        raise GitError(done.stderr.strip() or "GitHub couldn't create the repo.")


def create_pull_request(slug: str, *, head: str, base: str | None, title: str, body: str) -> str:
    """Open a pull request; returns its address."""
    title = title if len(title) <= 250 else f"{title[:249]}…"  # GitHub allows 256
    args = ["pr", "create", "--repo", slug, "--head", head, "--title", title, "--body", body]
    done = _gh(*args, *(["--base", base] if base else []))
    if done.returncode != 0:
        existing = _EXISTING_PR.search(done.stderr)
        if existing:
            # Opened by a try whose answer was lost.
            return existing.group(1)
        raise GitError(done.stderr.strip() or "GitHub couldn't open the pull request.")
    lines = [line for line in done.stdout.split() if line.startswith("https://")]
    return lines[-1] if lines else f"https://github.com/{slug}/pulls"


def signed_in_push_args() -> list[str]:
    """Options that make one https push to GitHub use `gh`'s active account,
    not another stored one. Your git config isn't changed."""
    if os.name == "nt" or accounts()[0] is None:
        return []
    return ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
