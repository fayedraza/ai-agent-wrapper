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
import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import redis

from brain.meta_planner.secret_files import is_secret_path, is_template
from brain.settings_router.router import sanitize_slug
from projects import github_cli
from projects.git_ops import GitError, init_repo, repo_root, run_git, scrub

from .apply_files import CHANGED_MESSAGE, apply_lock, content_hash, look, path_problem
from .errors import FilesChangedError, PushFailedError, PushRefusedError, StoreUnavailableError
from .mirror import Mirror, utc_now
from .models import (
    TERMINAL_STATUSES,
    EarlierPush,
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
NOT_ENDED = "This run hasn't ended yet. Push its files once it has."
RUN_EXECUTING = "Another run is working in this project. Push once it has ended."

_UNDER_WAY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")
_GITHUB = re.compile(r"(?:https://github\.com/|ssh://(?:git@)?github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?")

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


def _head(root: Path) -> str | None:
    return _line(root, "rev-parse", "-q", "--verify", "HEAD^{commit}")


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


def _push_urls(root: Path, remote: str) -> list[str]:
    return (_line(root, "remote", "get-url", "--push", "--all", remote) or "").splitlines()


def _shown_url(root: Path, remote: str) -> str:
    return scrub(" and ".join(_push_urls(root, remote)))


def _remotes(root: Path) -> list[PushRemote]:
    remotes = []
    for name in (_line(root, "remote") or "").splitlines():
        url = _shown_url(root, name)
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


def _secrets(path: str, data: bytes) -> list[str]:
    scanner = SecretScanner()
    scanner.text(data.decode("utf-8", errors="replace"))
    named = ["file name that often holds secrets"] if is_secret_path(path) and not is_template(path) else []
    return sorted({finding.kind for finding in scanner.findings}) + named


def _files(mirror: Mirror, run_id: str, root: Path, has_commits: bool) -> list[PushFile]:
    applied = {file.path: file for file in mirror.read_applied(run_id) if path_problem(file.path) is None}
    listed = [(path, "written") for path in applied] + [(path, "report") for path in _report_paths(root, run_id)]
    now: dict[str, bytes] = {}
    for path, _ in listed:
        data, problem = look(root, path)
        if data is not None and problem is None:
            now[path] = data
    ignored = _paths(root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", *now) if now else set()
    tracked = _paths(root, "ls-files", "-z", "--", *now) if now else set()
    edited = set(now)
    if now and has_commits:
        edited = _paths(root, "diff", "--name-only", "--relative", "-z", "HEAD", "--", *now)
    # On a disk that ignores case, git may know the file by another spelling.
    spelled = {p.casefold(): p for p in _paths(root, "ls-files", "-z")} if set(now) - tracked else {}
    files = []
    for path, kind in listed:
        if path not in now:
            note = "It isn't in the project any more, or can't be read."
            files.append(PushFile(path=path, kind=kind, can_push=False, ticked=False, notes=[note], hash=""))
            continue
        notes, can_push = [], True
        if path in ignored:
            can_push = False
            notes.append("Git ignores this file (.gitignore), so it isn't pushed.")
        elif path not in tracked and path.casefold() in spelled:
            can_push = False
            notes.append(f"Git knows this file as {spelled[path.casefold()]}. Commit it from your terminal.")
        elif path in tracked and path not in edited:
            can_push = False
            notes.append("Already committed.")
        if kind == "written" and content_hash(now[path]) != applied[path].after:
            notes.append("Changed since it was written from the run.")
        secrets = _secrets(path, now[path])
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
    if last is None or last.done or last.dropped or last.commit is not None or "branch" not in last.steps:
        return None
    return last.branch if last.branch == current else None


def _last(mirror: Mirror, run_id: str, root: Path) -> PushRecord | None:
    """The last push. A commit it made just before the app stopped, too
    late to be recorded, is recognised."""
    last = mirror.read_push(run_id)
    if last is None or last.done or last.commit is not None or last.before_commit is None:
        return last
    made = _line(root, "log", "-1", "--format=%H%x00%P%x00%B")
    if made is None or repo_root(root) is None:
        return last
    commit, parents, message = made.split("\0", 2)
    if commit != last.before_commit and parents == last.before_commit and message.strip() == last.message:
        return last.model_copy(update={"commit": commit, "steps": [*last.steps, "commit"]})
    return last


def _free_branch(root: Path, wanted: str) -> str:
    taken = {
        ref.split("/", 2)[2] if ref.startswith("refs/heads/") else ref.split("/", 3)[3]
        for ref in (_line(root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes") or "").splitlines()
        if ref.count("/") >= (2 if ref.startswith("refs/heads/") else 3)
    }
    name, n = wanted, 2
    while name in taken:
        name, n = f"{wanted}-{n}", n + 1
    return name


def _suggested_message(run: RunView) -> str:
    task = " ".join(SecretScanner().text(run.intent).split())
    if len(task) <= 2000:
        short = task
    else:
        cut = task[:1999].rsplit(" ", 1)[0].rstrip()
        short = f"{cut or task[:1999].rstrip()}…"
    return f"Add files from an AI Agent Wrapper run\n\nTask: {short}"


def preview_push(client: redis.Redis, run_id: str, project_root: Path) -> PushPreview:
    root = project_root.resolve()
    mirror = Mirror(client)
    run = mirror.read_run(run_id)
    preview = PushPreview(project_root=str(root), running=_pushing == run_id, last=_last(mirror, run_id, root))
    if run.status not in TERMINAL_STATUSES:
        preview.problem = NOT_ENDED
        return preview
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
    preview.head = _head(root)
    preview.remotes = _remotes(root)
    if login is not None:
        asked = [r for r in preview.remotes if r.github][:MAX_REMOTES_ASKED]

        def _remote_meta(remote: PushRemote) -> tuple[bool | None, str | None, tuple[int, str, str] | None]:
            slug = remote.github or ""
            private, default = github_cli.repo_info(slug)
            pr = None
            if preview.branch and preview.branch != default:
                pr = github_cli.open_pull_request(slug, preview.branch)
            return private, default, pr

        with ThreadPoolExecutor(max_workers=MAX_REMOTES_ASKED) as pool:
            for remote, (private, default, pr) in zip(asked, pool.map(_remote_meta, asked), strict=True):
                remote.private, remote.default_branch = private, default
                if pr is not None:
                    remote.open_pr_number, remote.open_pr_url, remote.open_pr_title = pr
    preview.made_branch = _made_branch(preview.last, preview.branch)
    preview.files = _files(mirror, run_id, root, preview.has_commits)
    preview.suggested_repo = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-.") or "project"
    slug = sanitize_slug(re.sub(r"[./\\]+", " ", SecretScanner().text(run.intent)))[:40].strip("-")
    preview.suggested_branch = _free_branch(root, f"run/{slug or run_id[:8]}")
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
    """The branches where a push would go, which can differ from where a
    fetch reads."""
    push, fetch = _push_urls(root, remote), _line(root, "remote", "get-url", remote)
    where = remote if push == [fetch] else (push or [remote])[0]
    done = run_git(root, *_sign_in(root, remote), "ls-remote", "--heads", "--", where, timeout=60)
    if done.returncode != 0:
        raise GitError(_output(done.stderr, f"{remote} could not be reached."))
    return {line.split("refs/heads/", 1)[1] for line in done.stdout.splitlines() if "refs/heads/" in line}


def _sign_in(root: Path, remote: str) -> list[str]:
    url = (_push_urls(root, remote) or [""])[0]
    return github_cli.signed_in_push_args() if urlsplit(url).hostname == "github.com" and url.startswith("https:") else []


def _check_branch_name(root: Path, name: str) -> str:
    clean = name.strip()
    done = run_git(root, "check-ref-format", "--branch", clean) if clean and not clean.startswith("-") else None
    if done is None or done.returncode != 0 or done.stdout.strip() != clean or "@{" in clean:
        raise PushRefusedError("That isn't a valid branch name.")
    if _line(root, "rev-parse", "-q", "--verify", f"refs/heads/{clean}") or clean == _branch(root):
        raise PushRefusedError(f"A branch named {clean} already exists. Choose another name.")
    local = (_line(root, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads") or "").splitlines()
    _check_nesting(clean, [*local, _branch(root) or ""])
    return clean


def _check_nesting(name: str, others: Iterable[str]) -> None:
    """Git can't have both `run` and `run/x`."""
    for other in others:
        if other and (other.startswith(f"{name}/") or name.startswith(f"{other}/")):
            raise PushRefusedError(f"{name} can't be used while there is a branch named {other}. Choose another name.")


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
    fails, the files it added are unstaged again."""
    tracked = _paths(root, "ls-files", "-z", "--", *paths)
    new = [path for path in paths if path not in tracked]
    before = _head(root)
    try:
        if new:
            _run(root, "--literal-pathspecs", "add", "--", *new, timeout=60, fallback="The files could not be added.")
        _run(
            root, "--literal-pathspecs", "commit", "-q", "-m", message, "--only", "--", *paths,
            timeout=COMMIT_TIMEOUT, fallback="git commit failed.",
        )
    except BaseException:
        made = _head(root)
        if made is not None and made != before:
            # The commit itself was made: only a hook after it failed.
            return made
        if new:
            # Only out of the index: the files themselves stay.
            done = run_git(root, "--literal-pathspecs", "rm", "-q", "-f", "--cached", "--ignore-unmatch", "--", *new)
            if done.returncode != 0:
                logger.warning("could not unstage files after a failed commit: %s", done.stderr)
        raise
    return _head(root) or ""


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
            self.record.repo_url, self.record.private = f"https://github.com/{slug}", private
            self.record.clone_url = github_cli.clone_url(slug)
            self.did("create")
        names = {remote.name for remote in _remotes(self.root)}
        name = next((n for n in ("origin", "github", *(f"github-{i}" for i in range(2, 100))) if n not in names))
        try:
            _run(self.root, "remote", "add", name, self.record.clone_url or "", timeout=15, fallback="git remote add failed.")
        except GitError as exc:
            raise GitError(f"{slug} was created on GitHub, but couldn't be connected to this project: {exc}") from exc
        self.record.remote, self.record.clone_url = name, None
        self.record.remote_url = _shown_url(self.root, name)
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
        self.record.before_commit = _head(self.root) or ""
        self.save()
        self.record.commit = _commit(self.root, self.record.message, [file.path for file in files])
        self.did("commit")
        self._check_commit(files)

    def _check_commit(self, files: list[PushFile]) -> None:
        """The developer's own hooks can change what is committed. That is
        theirs to decide, but not pushed before they have seen it."""
        approved = {file.path: file.hash for file in files}
        committed = _paths(self.root, "diff-tree", "--root", "--no-commit-id", "--name-only", "--relative", "-r", "-z", "HEAD")
        changed = sorted(committed - set(approved))
        for path, was in approved.items():
            data, _ = look(self.root, path)
            if data is None or content_hash(data) != was:
                changed.append(path)
        everything = _paths(self.root, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", "HEAD")
        if len(everything) > len(committed):
            changed.append("files outside this project's folder")
        if changed:
            raise GitError(
                f"A git hook changed what was committed ({', '.join(changed[:10])}), so it wasn't pushed. "
                "Look at the commit, then retry to push it as it is."
            )

    def push(self) -> None:
        remote, branch = self.record.remote or "", self.record.branch or ""
        for name in ([self.record.base] if self.record.push_base and self.record.base else []) + [branch]:
            _run(
                self.root, *_sign_in(self.root, remote), "push", "-q", "--set-upstream", "--", remote,
                f"refs/heads/{name}:refs/heads/{name}", timeout=PUSH_TIMEOUT, fallback="git push failed.",
            )
        self.did("push")

    def pull_request(self) -> None:
        remote = next((r for r in _remotes(self.root) if r.name == self.record.remote), None)
        if remote is None or remote.github is None:
            raise GitError("A pull request needs a remote on GitHub.")
        title, _, body = self.record.message.partition("\n")
        self.record.pull_request_url = github_cli.create_pull_request(
            remote.github, head=self.record.branch or "", base=self.record.pull_request_into or self.record.base, title=title, body=body.strip()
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
    last = _last(mirror, run_id, root)
    if last is not None and last.commit is not None and not last.done and not last.dropped:
        raise PushRefusedError("The last push isn't finished. Retry it, or stop it first.")
    if (request.new_repo is None) == (request.remote is None):
        raise PushRefusedError("Choose where to push: a new repo or one of the project's remotes.")
    if not request.message.strip() or "\0" in request.message:
        raise PushRefusedError("Write a commit message.")
    if (request.on_branch, request.head) != (_branch(root), _head(root)):
        raise PushRefusedError("The project's branch or latest commit changed since you looked. Check it again, then confirm.")
    scanner = SecretScanner()
    scanner.text(request.message)
    if scanner.findings:
        raise PushRefusedError(f"The commit message may contain a secret ({scanner.findings[0].kind}). Take it out first.")
    has_commits = _has_commits(root)
    chosen = _chosen(_files(mirror, run_id, root, has_commits), request)
    record = PushRecord(
        at=utc_now(), message=request.message.strip(), files=[file.path for file in chosen], account=request.account,
        earlier=_earlier(last),
    )
    made = _made_branch(last, _branch(root))
    if last is not None and not last.done and last.commit is None and last.remote and last.remote == request.remote:
        record.steps = [step for step in last.steps if step in ("create", "connect")]
    same_branch = bool(request.same_branch and has_commits and made is None)
    if request.same_branch and request.new_repo is not None:
        raise PushRefusedError("Choose an existing remote to push to the current branch.")
    if made is not None and last is not None:
        branch = made
        record.branch, record.base = made, last.base
        record.steps.append("branch")
    elif same_branch:
        branch = None
        record.branch = _branch(root)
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
        if last is not None and last.clone_url is not None and last.repo_url == f"https://github.com/{login}/{request.new_repo}":
            # Created by the push that failed, but not connected yet.
            if last.private != request.private:
                kind = "private" if last.private else "public"
                raise PushRefusedError(f"{request.new_repo} was already created as {kind}. Keep that, or choose another name.")
            record.private = last.private
            record.steps = ["create", *record.steps]
            record.repo_url, record.clone_url = last.repo_url, last.clone_url
        if request.pull_request:
            raise PushRefusedError("A new repo has nothing to open a pull request against yet.")
        record.push_base = has_commits
        return record, chosen, branch

    remote = next((r for r in _remotes(root) if r.name == request.remote), None)
    if remote is None:
        raise PushRefusedError("That remote isn't in this project any more.")
    if request.pull_request and (remote.github is None or (branch is None and not same_branch)):
        raise PushRefusedError("A pull request needs a new branch and a remote on GitHub.")
    if remote.github is not None and request.account is not None:
        login, _, _ = github_cli.accounts()
        if login != request.account:
            raise PushRefusedError(f"The active GitHub account changed from {request.account}. Check it, then confirm again.")
    if len(_push_urls(root, remote.name)) > 1:
        raise PushRefusedError(f"{remote.name} pushes to several addresses at once. Push from your terminal, or choose another remote.")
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
    if branch is not None:
        _check_nesting(branch, heads)
    if same_branch:
        current_branch = _branch(root) or ""
        default_branch = github_cli.repo_info(remote.github)[1] if remote.github else None
        if default_branch and current_branch == default_branch:
            raise PushRefusedError(
                f"Can't push directly to the default branch {default_branch}. Push to a new branch instead."
            )
        if not default_branch and current_branch in ("main", "master") and current_branch in heads:
            raise PushRefusedError(
                f"Can't push directly to {current_branch}. Push to a new branch instead."
            )
        existing_pr = github_cli.open_pull_request(remote.github, current_branch) if remote.github else None
        if existing_pr is not None:
            record.pull_request_url = existing_pr[1]
            wants_pr = False
        elif request.pull_request:
            if not heads:
                raise PushRefusedError("That repo is empty, so there is nothing to open a pull request against yet. Untick it to push anyway.")
            base = default_branch if default_branch in heads else None
            if base is None:
                raise PushRefusedError(f"No base branch was found on {remote.name} to open a pull request into. Untick it to push anyway.")
            record.pull_request_into = base
            wants_pr = True
        else:
            wants_pr = False
    else:
        if request.pull_request and not heads:
            raise PushRefusedError("That repo is empty, so there is nothing to open a pull request against yet. Untick it to push anyway.")
        if request.pull_request:
            # The repo's main branch, or else the branch the new one came from.
            _, default = github_cli.repo_info(remote.github or "")
            base = default if default in heads else record.base or _branch(root)
            if base not in heads:
                raise PushRefusedError(f"{base} isn't on {remote.name}, so a pull request has nothing to go into. Untick it to push anyway.")
            record.pull_request_into = base
        wants_pr = request.pull_request
    record.remote, record.remote_url = remote.name, remote.url
    record.push_base = has_commits and not heads and "create" in record.steps
    record.repo_url = f"https://github.com/{remote.github}" if remote.github else None
    record.wants_pull_request = wants_pr
    return record, chosen, branch


def _earlier(last: PushRecord | None) -> list[EarlierPush]:
    if last is None:
        return []
    finished = [EarlierPush(**last.model_dump(include=set(EarlierPush.model_fields)))] if "push" in last.steps else []
    return [*last.earlier, *finished][-20:]


def _check_resume(mirror: Mirror, run_id: str, root: Path, last: PushRecord | None) -> PushRecord:
    """Going on without a new confirm: only with exactly what was confirmed."""
    if last is None or last.commit is None or last.done or last.dropped:
        raise PushRefusedError("There is no unfinished push to go on with.")
    if _other_run(mirror, run_id, root):
        raise PushRefusedError(RUN_EXECUTING)
    if last.remote_url != _shown_url(root, last.remote or ""):
        raise PushRefusedError(f"{last.remote} doesn't point to the same place any more, so nothing was pushed.")
    if "push" not in last.steps and _line(root, "rev-parse", "-q", "--verify", f"refs/heads/{last.branch}") != last.commit:
        raise PushRefusedError(
            f"{last.branch} has changed since, so it wasn't pushed. Push it from your terminal, or stop this push."
        )
    if last.account is not None and _GITHUB.fullmatch(last.remote_url or ""):
        login, _, _ = github_cli.accounts()
        if login is not None and login != last.account:
            raise PushRefusedError(f"The active GitHub account is now {login}, not {last.account}. Switch back, then retry.")
    return last.model_copy(update={"error": None})


def push_run(client: redis.Redis, run_id: str, project_root: Path, request: PushRequest) -> PushPreview:
    global _pushing
    root = project_root.resolve()
    if not _push_lock.acquire(blocking=False):
        raise PushRefusedError(BUSY)
    _pushing = run_id
    try:
        pushed = _push(Mirror(client), run_id, root, request)
    finally:
        _pushing = None
        _push_lock.release()
    try:
        return preview_push(client, run_id, root)
    except Exception:  # noqa: BLE001 -- the push itself went well
        logger.exception("could not read the project after pushing run %s", run_id)
        return PushPreview(project_root=str(root), last=pushed)


def _push(mirror: Mirror, run_id: str, root: Path, request: PushRequest) -> PushRecord | None:
    chosen: list[PushFile] = []
    branch = None
    if mirror.read_run(run_id).status not in TERMINAL_STATUSES:
        raise PushRefusedError(NOT_ENDED)
    try:
        if request.init:
            if _other_run(mirror, run_id, root):
                raise PushRefusedError(RUN_EXECUTING)
            init_repo(root)
            return None
        if request.drop:
            last = _last(mirror, run_id, root)
            if last is not None and not last.done:
                last = last.model_copy(update={"dropped": True, "error": None})
                mirror.write_push(run_id, last)
            return last
        if request.resume:
            record = _check_resume(mirror, run_id, root, _last(mirror, run_id, root))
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
            # Nothing writes the run's files into the project meanwhile.
            with apply_lock:
                push.branch(branch)
                push.commit(chosen)
        push.finish()
    except (GitError, OSError) as exc:
        record.error = str(exc) if isinstance(exc, GitError) else f"The project couldn't be read: {exc.strerror or exc}."
        push.save()
        raise PushFailedError(record.error) from exc
    except Exception:
        record.error = "Something went wrong in the app. See the backend's log."
        try:
            push.save()
        except StoreUnavailableError:
            logger.warning("could not record a failed push of run %s", run_id)
        raise
    return record


# --- Quick Chat push (no Redis run required) -----------------------------


class _MemoryMirror:
    """Minimal in-memory Mirror stand-in for pushing files written from Regular Chat."""

    def __init__(self) -> None:
        self.record: PushRecord | None = None

    def write_push(self, _run_id: str, record: PushRecord) -> None:
        self.record = record


def _uncommitted_chat_paths(root: Path) -> list[str]:
    """Fallback when Regular Chat has no in-memory writtenPaths (e.g. after a page refresh):
    list modified/untracked files in `root` that are safe to push."""
    done = run_git(root, "status", "--porcelain", "-uall", "-z")
    if done.returncode != 0 or not done.stdout:
        return []
    found: list[str] = []
    entries = done.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status = entry[:2]
        path = entry[3:]
        if "R" in status or "C" in status:
            i += 1  # skip the original path in -z rename output
        if "D" in status:
            continue
        if path_problem(path) is None:
            found.append(path)
    return found


def _chat_files(root: Path, paths: list[str], has_commits: bool) -> list[PushFile]:
    unique_paths = list(dict.fromkeys(p.strip() for p in paths if p and p.strip()))
    if not unique_paths:
        unique_paths = _uncommitted_chat_paths(root)
    now: dict[str, bytes] = {}
    for path in unique_paths:
        if path_problem(path) is not None:
            continue
        data, problem = look(root, path)
        if data is not None and problem is None:
            now[path] = data
    ignored = _paths(root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", *now) if now else set()
    tracked = _paths(root, "ls-files", "-z", "--", *now) if now else set()
    edited = set(now)
    if now and has_commits:
        edited = _paths(root, "diff", "--name-only", "--relative", "-z", "HEAD", "--", *now)
    spelled = {p.casefold(): p for p in _paths(root, "ls-files", "-z")} if set(now) - tracked else {}
    files: list[PushFile] = []
    for path in unique_paths:
        if path not in now:
            note = "It isn't in the project any more, or can't be read."
            files.append(PushFile(path=path, kind="written", can_push=False, ticked=False, notes=[note], hash=""))
            continue
        notes, can_push = [], True
        if path in ignored:
            can_push = False
            notes.append("Git ignores this file (.gitignore), so it isn't pushed.")
        elif path not in tracked and path.casefold() in spelled:
            can_push = False
            notes.append(f"Git knows this file as {spelled[path.casefold()]}. Commit it from your terminal.")
        elif path in tracked and path not in edited:
            can_push = False
            notes.append("Already committed.")
        secrets = _secrets(path, now[path])
        files.append(
            PushFile(
                path=path,
                kind="written",
                can_push=can_push,
                ticked=can_push,
                notes=notes,
                secrets=secrets if can_push else [],
                hash=content_hash(now[path]),
            )
        )
    return files


def _suggested_chat_message(task: str) -> str:
    clean = " ".join(SecretScanner().text(task).split())
    if not clean:
        return "Update files from AI Agent Wrapper chat"
    if len(clean) <= 2000:
        short = clean
    else:
        cut = clean[:1999].rsplit(" ", 1)[0].rstrip()
        short = f"{cut or clean[:1999].rstrip()}…"
    return f"Update files from AI Agent Wrapper chat\n\nTask: {short}"


def preview_chat_push(
    project_root: Path,
    paths: list[str],
    *,
    task: str = "",
    last: PushRecord | None = None,
) -> PushPreview:
    root = project_root.resolve()
    preview = PushPreview(project_root=str(root), running=_pushing == "quick-chat", last=last)
    if repo_root(root) is None:
        run_git(root, "--version")
        preview.not_a_repo = True
        preview.problem = NOT_A_REPO
        return preview
    login, others, problem = github_cli.accounts()
    preview.account = GitHubAccount(login=login, other_accounts=others, problem=problem)
    preview.problem = _repo_problem(root)
    preview.branch = _branch(root)
    preview.has_commits = _has_commits(root)
    preview.head = _head(root)
    preview.remotes = _remotes(root)
    if login is not None:
        asked = [r for r in preview.remotes if r.github][:MAX_REMOTES_ASKED]

        def _remote_meta(remote: PushRemote) -> tuple[bool | None, str | None, tuple[int, str, str] | None]:
            slug = remote.github or ""
            private, default = github_cli.repo_info(slug)
            pr = None
            if preview.branch and preview.branch != default:
                pr = github_cli.open_pull_request(slug, preview.branch)
            return private, default, pr

        with ThreadPoolExecutor(max_workers=MAX_REMOTES_ASKED) as pool:
            for remote, (private, default, pr) in zip(asked, pool.map(_remote_meta, asked), strict=True):
                remote.private, remote.default_branch = private, default
                if pr is not None:
                    remote.open_pr_number, remote.open_pr_url, remote.open_pr_title = pr
    preview.files = _chat_files(root, paths, preview.has_commits)
    preview.suggested_repo = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-.") or "project"
    clean_task = SecretScanner().text(task).strip()
    slug = sanitize_slug(re.sub(r"[./\\]+", " ", clean_task))[:40].strip("-") if clean_task else "changes"
    preview.suggested_branch = _free_branch(root, f"chat/{slug or 'changes'}")
    preview.suggested_message = _suggested_chat_message(task)
    return preview


def _prepare_chat(
    root: Path, paths: list[str], request: PushRequest
) -> tuple[PushRecord, list[PushFile], str | None]:
    if repo_root(root) is None:
        raise PushRefusedError(NOT_A_REPO)
    problem = _repo_problem(root)
    if problem is not None:
        raise PushRefusedError(problem)
    if (request.new_repo is None) == (request.remote is None):
        raise PushRefusedError("Choose where to push: a new repo or one of the project's remotes.")
    if not request.message.strip() or "\0" in request.message:
        raise PushRefusedError("Write a commit message.")
    if (request.on_branch, request.head) != (_branch(root), _head(root)):
        raise PushRefusedError(
            "The project's branch or latest commit changed since you looked. Check it again, then confirm."
        )
    scanner = SecretScanner()
    scanner.text(request.message)
    if scanner.findings:
        raise PushRefusedError(f"The commit message may contain a secret ({scanner.findings[0].kind}). Take it out first.")
    has_commits = _has_commits(root)
    chosen = _chosen(_chat_files(root, paths, has_commits), request)
    record = PushRecord(
        at=utc_now(),
        message=request.message.strip(),
        files=[file.path for file in chosen],
        account=request.account,
    )
    same_branch = bool(request.same_branch and has_commits)
    if request.same_branch and request.new_repo is not None:
        raise PushRefusedError("Choose an existing remote to push to the current branch.")
    if same_branch:
        branch = None
        record.branch = _branch(root)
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
        if request.pull_request:
            raise PushRefusedError("A new repo has nothing to open a pull request against yet.")
        record.push_base = has_commits
        return record, chosen, branch

    remote = next((r for r in _remotes(root) if r.name == request.remote), None)
    if remote is None:
        raise PushRefusedError("That remote isn't in this project any more.")
    if request.pull_request and (remote.github is None or (branch is None and not same_branch)):
        raise PushRefusedError("A pull request needs a new branch and a remote on GitHub.")
    if remote.github is not None and request.account is not None:
        login, _, _ = github_cli.accounts()
        if login != request.account:
            raise PushRefusedError(
                f"The active GitHub account changed from {request.account}. Check it, then confirm again."
            )
    if len(_push_urls(root, remote.name)) > 1:
        raise PushRefusedError(
            f"{remote.name} pushes to several addresses at once. Push from your terminal, or choose another remote."
        )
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
    if branch is not None:
        _check_nesting(branch, heads)
    if same_branch:
        current_branch = _branch(root) or ""
        default_branch = github_cli.repo_info(remote.github)[1] if remote.github else None
        if default_branch and current_branch == default_branch:
            raise PushRefusedError(
                f"Can't push directly to the default branch {default_branch}. Push to a new branch instead."
            )
        if not default_branch and current_branch in ("main", "master") and current_branch in heads:
            raise PushRefusedError(
                f"Can't push directly to {current_branch}. Push to a new branch instead."
            )
        existing_pr = github_cli.open_pull_request(remote.github, current_branch) if remote.github else None
        if existing_pr is not None:
            record.pull_request_url = existing_pr[1]
            wants_pr = False
        elif request.pull_request:
            if not heads:
                raise PushRefusedError(
                    "That repo is empty, so there is nothing to open a pull request against yet. Untick it to push anyway."
                )
            base = default_branch if default_branch in heads else None
            if base is None:
                raise PushRefusedError(
                    f"No base branch was found on {remote.name} to open a pull request into. Untick it to push anyway."
                )
            record.pull_request_into = base
            wants_pr = True
        else:
            wants_pr = False
    else:
        if request.pull_request and not heads:
            raise PushRefusedError(
                "That repo is empty, so there is nothing to open a pull request against yet. Untick it to push anyway."
            )
        if request.pull_request:
            _, default = github_cli.repo_info(remote.github or "")
            base = default if default in heads else record.base or _branch(root)
            if base not in heads:
                raise PushRefusedError(
                    f"{base} isn't on {remote.name}, so a pull request has nothing to go into. Untick it to push anyway."
                )
            record.pull_request_into = base
        wants_pr = request.pull_request
    record.remote, record.remote_url = remote.name, remote.url
    record.push_base = has_commits and not heads and "create" in record.steps
    record.repo_url = f"https://github.com/{remote.github}" if remote.github else None
    record.wants_pull_request = wants_pr
    return record, chosen, branch


def push_chat(
    project_root: Path, paths: list[str], request: PushRequest, *, task: str = ""
) -> PushPreview:
    global _pushing
    root = project_root.resolve()
    if not _push_lock.acquire(blocking=False):
        raise PushRefusedError(BUSY)
    _pushing = "quick-chat"
    pushed: PushRecord | None = None
    try:
        try:
            if request.init:
                init_repo(root)
                return preview_chat_push(root, paths, task=task)
            record, chosen, branch = _prepare_chat(root, paths, request)
        except GitError as exc:
            raise PushRefusedError(str(exc)) from exc

        mirror = _MemoryMirror()
        push = _Push(mirror, "quick-chat", root, record)  # type: ignore[arg-type]
        push.save()
        try:
            if request.new_repo is not None:
                push.create_and_connect(f"{request.account}/{request.new_repo}", request.private)
            with apply_lock:
                push.branch(branch)
                push.commit(chosen)
            push.finish()
        except (GitError, OSError) as exc:
            record.error = str(exc) if isinstance(exc, GitError) else f"The project couldn't be read: {exc.strerror or exc}."
            push.save()
            raise PushFailedError(record.error) from exc
        pushed = record
    finally:
        _pushing = None
        _push_lock.release()
    try:
        return preview_chat_push(root, paths, task=task, last=pushed)
    except Exception:  # noqa: BLE001
        logger.exception("could not read the project after pushing chat files")
        return PushPreview(project_root=str(root), last=pushed)
