"""Commit the files written from a run and push them (Story 6.2).

The only code that commits or pushes. It starts only on the developer's
confirm, commits only the files they were shown, if those are still the
same, and uses their own git and `gh` sign-in. It never forces, merges,
deletes, or changes an existing remote.

A push is up to six steps: create the repo, connect it as a remote, make a
branch, commit, push, open a pull request. Each is recorded with the run as
it finishes, so trying again goes on from there.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import urlsplit

import redis

from brain.meta_planner.secret_files import is_secret_path
from brain.settings_router.router import sanitize_slug
from projects import github_cli
from projects.git_ops import GitError, init_repo, repo_root, run_git, scrub

from .apply_files import CHANGED_MESSAGE, content_hash, look, path_problem
from .errors import FilesChangedError, PushFailedError, PushRefusedError
from .mirror import Mirror, utc_now
from .models import (
    TERMINAL_STATUSES,
    GitHubAccount,
    PushFile,
    PushPreview,
    PushRecord,
    PushRemote,
    PushRequest,
    PushStep,
    RunView,
)
from .runs import in_project
from .saved_runs import list_saved
from .secret_scan import SecretScanner

logger = logging.getLogger(__name__)

PUSH_TIMEOUT = 180
COMMIT_TIMEOUT = 120  # the developer's hooks run too
MAX_OUTPUT_CHARS = 2000
MAX_REPORT_FILES = 500
MAX_REMOTES_ASKED = 5

NOT_A_REPO = "This project isn't a git repo yet."
DETACHED = "This project isn't on a branch. Switch to one first."
UNDER_WAY = "A merge, rebase or similar is under way in this repo. Finish it in your terminal first."
NO_IDENTITY = (
    "Git doesn't know who you are yet. Run `git config --global user.name \"Your Name\"` and "
    "`git config --global user.email \"you@example.com\"`, then try again."
)
BUSY = "A push is already running. Wait for it to finish."
RUN_EXECUTING = "Another run is working in this project. Push once it has ended."

_UNDER_WAY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")
_GITHUB = re.compile(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?")

_push_lock = threading.Lock()
# The run being pushed now, so a reloaded page can say so.
_pushing: str | None = None


# --- reading the repo ----------------------------------------------------


def _paths(root: Path, *args: str) -> set[str]:
    """Paths from a `-z` listing, relative to `root`."""
    done = run_git(root, "--literal-pathspecs", *args)
    if done.returncode != 0:
        raise GitError(done.stderr.strip() or "The project's files could not be read.")
    return {path for path in done.stdout.split("\0") if path}


def _line(root: Path, *args: str) -> str | None:
    done = run_git(root, *args)
    return done.stdout.strip() or None if done.returncode == 0 else None


def _has_commits(root: Path) -> bool:
    return _line(root, "rev-parse", "-q", "--verify", "HEAD^{commit}") is not None


def _branch(root: Path) -> str | None:
    return _line(root, "symbolic-ref", "-q", "--short", "HEAD")


def _identity(root: Path) -> bool:
    names = (("GIT_AUTHOR_NAME", "user.name"), ("GIT_AUTHOR_EMAIL", "user.email"))
    return all(os.environ.get(env) or _line(root, "config", "--get", key) for env, key in names)


def _is_under_way(root: Path) -> bool:
    for name in _UNDER_WAY:
        path = _line(root, "rev-parse", "--git-path", name)
        if path and (root / path).exists():
            return True
    return False


def _remotes(root: Path) -> list[PushRemote]:
    remotes = []
    for name in (_line(root, "remote") or "").splitlines():
        url = scrub(_line(root, "remote", "get-url", "--push", name) or "")
        match = _GITHUB.fullmatch(url)
        remotes.append(PushRemote(name=name, url=url, github=match.group(1) if match else None))
    return remotes


def _repo_problem(root: Path) -> str | None:
    if _branch(root) is None:
        return DETACHED
    if _is_under_way(root):
        return UNDER_WAY
    return None if _identity(root) else NO_IDENTITY


def _other_run(mirror: Mirror, run_id: str, root: Path) -> bool:
    return any(
        run.readable and run.run_id != run_id and run.status not in TERMINAL_STATUSES and in_project(run, root)
        and run.project_root is not None
        for run in mirror.list_runs()
    )


# --- preview -------------------------------------------------------------


def _report_paths(root: Path, run_id: str) -> list[str]:
    folder = next((run.saved_in for run in list_saved(root) if run.run_id == run_id), None)
    if folder is None:
        return []
    found = [p.relative_to(root).as_posix() for p in sorted((root / folder).rglob("*")) if p.is_file() and not p.is_symlink()]
    return found[:MAX_REPORT_FILES]


def _files(mirror: Mirror, run_id: str, root: Path, has_commits: bool) -> list[PushFile]:
    applied = {file.path: file for file in mirror.read_applied(run_id) if path_problem(file.path) is None}
    listed = [(path, "written") for path in applied] + [(path, "report") for path in _report_paths(root, run_id)]
    now: dict[str, bytes] = {}
    for path, _ in listed:
        data, problem = look(root, path)
        if data is not None and problem is None:
            now[path] = data
    if not now:
        return []
    ignored = _paths(root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", *now)
    tracked = _paths(root, "ls-files", "-z", "--", *now)
    edited = _paths(root, "diff", "--name-only", "--relative", "-z", "HEAD", "--", *now) if has_commits else set(now)
    files = []
    for path, kind in listed:
        if path not in now:
            continue
        notes, can_push = [], True
        if path in ignored:
            can_push = False
            notes.append("Git ignores this file (.gitignore), so it isn't pushed.")
        elif path in tracked and path not in edited:
            can_push = False
            notes.append("Already committed.")
        if kind == "written" and content_hash(now[path]) != applied[path].after:
            notes.append("Changed since it was written from the run.")
        scanner = SecretScanner()
        scanner.text(now[path].decode("utf-8", errors="replace"))
        secrets = sorted({finding.kind for finding in scanner.findings})
        if is_secret_path(path):
            secrets.append("file name that often holds secrets")
        files.append(
            PushFile(
                path=path, kind=kind, can_push=can_push, ticked=can_push and kind == "written",
                notes=notes, secrets=secrets if can_push else [], hash=content_hash(now[path]),
            )
        )
    return files


def _made_branch(last: PushRecord | None, current: str | None) -> str | None:
    """The branch made by a push that then failed to commit, if it is still
    checked out: trying again uses it."""
    if last is None or last.done or last.commit is not None or "branch" not in last.steps:
        return None
    return last.branch if last.branch == current else None


def _suggested_message(run: RunView) -> str:
    task = " ".join(SecretScanner().text(run.intent).split())
    short = task if len(task) <= 300 else f"{task[:299].rstrip()}…"
    return f"Add files from a Claude Wrapper run\n\nTask: {short}"


def preview_push(client: redis.Redis, run_id: str, project_root: Path) -> PushPreview:
    root = project_root.resolve()
    mirror = Mirror(client)
    run = mirror.read_run(run_id)
    preview = PushPreview(project_root=str(root), running=_pushing == run_id, last=mirror.read_push(run_id))
    if repo_root(root) is None:
        # Also when git is missing: run_git then says so.
        run_git(root, "--version")
        preview.not_a_repo = True
        preview.problem = NOT_A_REPO
        return preview
    login, others, problem = github_cli.accounts()
    preview.account = GitHubAccount(login=login, other_accounts=others, problem=problem)
    preview.problem = _repo_problem(root)
    preview.branch = _branch(root)
    preview.has_commits = _has_commits(root)
    preview.remotes = _remotes(root)
    if login is not None:
        for remote in [r for r in preview.remotes if r.github][:MAX_REMOTES_ASKED]:
            remote.private = github_cli.is_private(remote.github or "")
    preview.made_branch = _made_branch(preview.last, preview.branch)
    preview.files = _files(mirror, run_id, root, preview.has_commits)
    preview.suggested_repo = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-.") or "project"
    slug = sanitize_slug(re.sub(r"[./\\]+", " ", SecretScanner().text(run.intent)))[:40].strip("-")
    preview.suggested_branch = f"run/{slug or run_id[:8]}"
    preview.suggested_message = _suggested_message(run)
    return preview


# --- pushing -------------------------------------------------------------


def _output(done_text: str, fallback: str) -> str:
    text = SecretScanner().text(scrub(done_text)).strip()
    return text[-MAX_OUTPUT_CHARS:] if text else fallback


def _run(root: Path, *args: str, timeout: float, fallback: str) -> None:
    done = run_git(root, *args, timeout=timeout)
    if done.returncode != 0:
        raise GitError(_output(f"{done.stdout}\n{done.stderr}", fallback))


def _remote_heads(root: Path, remote: str) -> set[str]:
    done = run_git(root, *_sign_in(root, remote), "ls-remote", "--heads", "--", remote, timeout=60)
    if done.returncode != 0:
        raise GitError(_output(done.stderr, f"{remote} could not be reached."))
    return {line.split("refs/heads/", 1)[1] for line in done.stdout.splitlines() if "refs/heads/" in line}


def _sign_in(root: Path, remote: str) -> list[str]:
    url = _line(root, "remote", "get-url", "--push", remote) or ""
    return github_cli.signed_in_push_args() if urlsplit(url).hostname == "github.com" and url.startswith("https:") else []


def _check_branch_name(root: Path, name: str) -> str:
    clean = name.strip()
    done = run_git(root, "check-ref-format", "--branch", clean) if clean and not clean.startswith("-") else None
    if done is None or done.returncode != 0 or done.stdout.strip() != clean or "@{" in clean:
        raise PushRefusedError("That isn't a valid branch name.")
    if _line(root, "rev-parse", "-q", "--verify", f"refs/heads/{clean}") or clean == _branch(root):
        raise PushRefusedError(f"A branch named {clean} already exists. Choose another name.")
    return clean


def _chosen(files: list[PushFile], request: PushRequest) -> list[PushFile]:
    if not request.files:
        raise PushRefusedError("Tick at least one file to push.")
    by_path = {file.path: file for file in files}
    chosen = []
    for choice in request.files:
        file = by_path.get(choice.path)
        if file is None or file.hash != choice.hash:
            raise FilesChangedError(CHANGED_MESSAGE.replace("written", "pushed"))
        if not file.can_push:
            raise PushRefusedError(f"{file.path} can't be pushed. {' '.join(file.notes)}")
        if file.secrets and not choice.push_anyway:
            raise PushRefusedError(
                f"{file.path} may contain a secret ({', '.join(file.secrets)}). Tick \"Push anyway\" for it, or leave it out."
            )
        chosen.append(file)
    return list({file.path: file for file in chosen}.values())


def _commit(root: Path, message: str, paths: list[str]) -> str:
    """Commit exactly `paths`; whatever else is staged stays staged. If it
    fails, the index is as it was."""
    tracked = _paths(root, "ls-files", "-z", "--", *paths)
    new = [path for path in paths if path not in tracked]
    index = root / (_line(root, "rev-parse", "--git-path", "index") or ".git/index")
    before = index.read_bytes() if index.exists() else None
    try:
        if new:
            _run(root, "--literal-pathspecs", "add", "--", *new, timeout=60, fallback="The files could not be added.")
        _run(
            root, "--literal-pathspecs", "commit", "-q", "-m", message, "--only", "--", *paths,
            timeout=COMMIT_TIMEOUT, fallback="git commit failed.",
        )
    except BaseException:
        if new:
            _restore_index(index, before)
        raise
    return _line(root, "rev-parse", "HEAD") or ""


def _restore_index(index: Path, before: bytes | None) -> None:
    try:
        if before is None:
            index.unlink(missing_ok=True)
            return
        temporary = index.with_name(f"{index.name}.claude-wrapper")
        temporary.write_bytes(before)
        shutil.copymode(index, temporary)
        os.replace(temporary, index)
    except OSError:
        logger.exception("could not restore the git index")


class _Push:
    """One push: does each step that isn't recorded yet, and records it."""

    def __init__(self, mirror: Mirror, run_id: str, root: Path, record: PushRecord) -> None:
        self.mirror, self.run_id, self.root, self.record = mirror, run_id, root, record

    def save(self) -> None:
        self.mirror.write_push(self.run_id, self.record)

    def did(self, step: PushStep) -> None:
        self.record.steps.append(step)
        self.save()

    def create_and_connect(self, slug: str, private: bool) -> None:
        if "create" not in self.record.steps:
            github_cli.create_repo(slug, private=private)
            self.record.repo_url = f"https://github.com/{slug}"
            self.record.clone_url = github_cli.clone_url(slug)
            self.did("create")
        names = {remote.name for remote in _remotes(self.root)}
        name = next((n for n in ("origin", "github", *(f"github-{i}" for i in range(2, 100))) if n not in names))
        _run(self.root, "remote", "add", name, self.record.clone_url or "", timeout=15, fallback="The repo could not be connected.")
        self.record.remote, self.record.clone_url = name, None
        self.did("connect")

    def branch(self, name: str | None) -> None:
        if "branch" in self.record.steps:
            return
        if name is not None:
            self.record.base = _branch(self.root)
            _run(self.root, "switch", "-q", "-c", name, timeout=15, fallback=f"Could not create {name}.")
            self.record.branch = name
            self.did("branch")
        else:
            self.record.branch = _branch(self.root)

    def commit(self, files: list[PushFile]) -> None:
        # Again, now that the other steps have taken their time: the same
        # content was scanned for secrets.
        for file in files:
            data, problem = look(self.root, file.path)
            if data is None or problem is not None or content_hash(data) != file.hash:
                raise GitError(f"{file.path} changed while pushing, so nothing was committed. Review the files again.")
        self.record.commit = _commit(self.root, self.record.message, [file.path for file in files])
        self.did("commit")

    def push(self) -> None:
        remote, branch = self.record.remote or "", self.record.branch or ""
        _run(
            self.root, *_sign_in(self.root, remote), "push", "-q", "--set-upstream", "--", remote,
            f"refs/heads/{branch}:refs/heads/{branch}", timeout=PUSH_TIMEOUT, fallback="git push failed.",
        )
        self.did("push")

    def pull_request(self) -> None:
        remote = next((r for r in _remotes(self.root) if r.name == self.record.remote), None)
        if remote is None or remote.github is None:
            raise GitError("A pull request needs a remote on GitHub.")
        base = self.record.base if self.record.base in _remote_heads(self.root, remote.name) else None
        title, _, body = self.record.message.partition("\n")
        self.record.pull_request_url = github_cli.create_pull_request(
            remote.github, head=self.record.branch or "", base=base, title=title, body=body.strip()
        )
        self.did("pull_request")

    def finish(self) -> None:
        """Everything after the commit."""
        if "push" not in self.record.steps:
            self.push()
        if self.record.wants_pull_request and "pull_request" not in self.record.steps:
            self.pull_request()
        self.record.done = True
        self.save()


def _prepare(mirror: Mirror, run_id: str, root: Path, request: PushRequest) -> tuple[PushRecord, list[PushFile], str | None]:
    """Every check that can be made before the first step."""
    if repo_root(root) is None:
        raise PushRefusedError(NOT_A_REPO)
    problem = _repo_problem(root)
    if problem is not None:
        raise PushRefusedError(problem)
    if _other_run(mirror, run_id, root):
        raise PushRefusedError(RUN_EXECUTING)
    if (request.new_repo is None) == (request.remote is None):
        raise PushRefusedError("Choose where to push: a new repo or one of the project's remotes.")
    if not request.message.strip():
        raise PushRefusedError("Write a commit message.")
    has_commits = _has_commits(root)
    chosen = _chosen(_files(mirror, run_id, root, has_commits), request)
    last = mirror.read_push(run_id)
    record = PushRecord(at=utc_now(), message=request.message.strip(), files=[file.path for file in chosen])
    made = _made_branch(last, _branch(root))
    if last is not None and not last.done and last.commit is None and last.remote and last.remote == request.remote:
        record.steps = [step for step in last.steps if step in ("create", "connect")]
    if made is not None and last is not None:
        branch = made
        record.branch, record.base = made, last.base
        record.steps.append("branch")
    else:
        branch = _check_branch_name(root, request.branch or "") if has_commits else None
    if request.new_repo is not None:
        login, _, gh_problem = github_cli.accounts()
        if login is None:
            raise PushRefusedError(gh_problem or github_cli.GH_SIGNED_OUT)
        if login != request.account:
            raise PushRefusedError(f"The active GitHub account is now {login}. Check it, then confirm again.")
        if not github_cli.REPO_NAME.fullmatch(request.new_repo) or request.new_repo in (".", ".."):
            raise PushRefusedError("A repo name can have letters, digits, dots, dashes and underscores.")
        if last is not None and last.clone_url is not None:
            # Created by the push that failed, but not connected yet.
            record.steps = ["create", *record.steps]
            record.repo_url, record.clone_url = last.repo_url, last.clone_url
        if request.pull_request:
            raise PushRefusedError("A new repo has nothing to open a pull request against yet.")
        return record, chosen, branch

    remote = next((r for r in _remotes(root) if r.name == request.remote), None)
    if remote is None:
        raise PushRefusedError("That remote isn't in this project any more.")
    if request.pull_request and (remote.github is None or branch is None):
        raise PushRefusedError("A pull request needs a new branch and a remote on GitHub.")
    try:
        heads = _remote_heads(root, remote.name)
    except GitError as exc:
        raise PushRefusedError(str(exc)) from None
    if heads and not has_commits:
        raise PushRefusedError(
            f"{remote.name} already has commits and this project has none, so they can't be joined. "
            "Choose a new repo, or clone that one and run in it."
        )
    if branch is not None and branch in heads:
        raise PushRefusedError(f"{remote.name} already has a branch named {branch}. Choose another name.")
    if request.pull_request and not heads:
        raise PushRefusedError("That repo is empty, so there is nothing to open a pull request against yet.")
    record.remote = remote.name
    record.repo_url = f"https://github.com/{remote.github}" if remote.github else None
    record.wants_pull_request = request.pull_request
    return record, chosen, branch


def push_run(client: redis.Redis, run_id: str, project_root: Path, request: PushRequest) -> PushPreview:
    global _pushing
    root = project_root.resolve()
    if not _push_lock.acquire(blocking=False):
        raise PushRefusedError(BUSY)
    _pushing = run_id
    try:
        _push(Mirror(client), run_id, root, request)
    finally:
        _pushing = None
        _push_lock.release()
    return preview_push(client, run_id, root)


def _push(mirror: Mirror, run_id: str, root: Path, request: PushRequest) -> None:
    chosen: list[PushFile] = []
    branch = None
    try:
        if request.init:
            if _other_run(mirror, run_id, root):
                raise PushRefusedError(RUN_EXECUTING)
            init_repo(root)
            return
        if request.resume:
            last = mirror.read_push(run_id)
            if last is None or last.commit is None or last.done:
                raise PushRefusedError("There is no unfinished push to go on with.")
            record = last.model_copy(update={"error": None})
        else:
            record, chosen, branch = _prepare(mirror, run_id, root, request)
    except GitError as exc:
        raise PushRefusedError(str(exc)) from exc

    push = _Push(mirror, run_id, root, record)
    # First of all, so nothing starts that can't be recorded.
    push.save()
    try:
        if not request.resume:
            if request.new_repo is not None:
                push.create_and_connect(f"{request.account}/{request.new_repo}", request.private)
            push.branch(branch)
            push.commit(chosen)
        push.finish()
    except GitError as exc:
        record.error = str(exc)
        push.save()
        raise PushFailedError(str(exc)) from exc
