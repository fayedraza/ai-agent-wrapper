"""Review the files a run proposes and write the approved ones (Story 6.1).

The only code that writes a project's own files. Paths come from an agent's
reply, so each is checked as text, then on disk, one folder at a time, and
again just before writing. Nothing is written unless what the developer
reviewed (the proposed content and the file on disk) is still the same, and
a failed write puts back every file already written.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import logging
import os
import stat
import threading
import unicodedata
import uuid
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import redis

from brain.meta_planner.prompt_limits import MAX_EMBEDDED_CHARS, MAX_FILE_CHARS
from brain.meta_planner.secret_files import is_secret_path, is_template

from .errors import (
    FileNotAllowedError,
    FilesChangedError,
    FilesNotReadyError,
    FilesWriteFailedError,
    StoreUnavailableError,
)
from .mirror import Mirror, utc_now
from .models import (
    TERMINAL_STATUSES,
    AppliedFile,
    AppliedFileView,
    FileChange,
    FileChoice,
    FilesReview,
    OtherVersion,
    PendingChange,
    ProposedFileView,
    RunAgentView,
    RunChanges,
    RunView,
)
from .proposed_files import ProposedFile, described_change, guess_files, has_files, read_files
from .saved_runs import OUTPUT_DIR_NAME
from .secret_scan import HIDDEN_SECRET, SecretScanner

logger = logging.getLogger(__name__)

# Never written, wherever in the path they are: Git's own files and hooks,
# Claude Code's configuration, and saved runs.
PROTECTED_NAMES = frozenset({".git", ".claude", ".mcp.json", OUTPUT_DIR_NAME})
# Files that tools run by themselves, so worth a look before writing.
_RUNS_BY_ITSELF = frozenset({".vscode", ".devcontainer", ".husky", ".envrc", ".pre-commit-config.yaml", ".gitlab-ci.yml"})
MAX_PATH_CHARS = 400
MAX_DISK_BYTES = 5 * 1024 * 1024
MAX_DIFF_LINES = 5000

CHANGED_MESSAGE = "Something changed since you reviewed these files, so nothing was written. Review them again."

# One apply at a time: the check and the writes belong together.
apply_lock = threading.Lock()


# --- paths ---------------------------------------------------------------


def _key(path: str) -> str:
    """Paths that are the same file on a Mac or Windows disk are equal here."""
    return unicodedata.normalize("NFC", path).casefold()


def path_problem(path: str) -> str | None:
    """Why a proposed path is refused, judged as text; None if it is fine."""
    if not path:
        return "It has no path."
    if len(path) > MAX_PATH_CHARS or not path.isprintable() or "\\" in path or ":" in path:
        return "The path isn't valid."
    if path.startswith(("/", "~")):
        return "The path is outside the project."
    parts = path.split("/")
    if ".." in parts:
        return "The path is outside the project."
    if any(part in ("", ".") or part != part.strip() or part.endswith(".") for part in parts):
        return "The path isn't valid."
    protected = next((part for part in parts if _key(part) in PROTECTED_NAMES), None)
    if protected is not None:
        return f"This app never writes to {protected}."
    return None


def look(root: Path, path: str) -> tuple[bytes | None, str | None]:
    """The file at `path` now (None if there is none), and why it can't be
    written there, if it can't. Never follows a link."""
    current = root
    parts = path.split("/")
    try:
        for index, part in enumerate(parts):
            current = current / part
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                return None, None
            if stat.S_ISLNK(mode):
                return None, f"{'/'.join(parts[: index + 1])} is a link to somewhere else."
            last = index == len(parts) - 1
            if not last and not stat.S_ISDIR(mode):
                return None, f"{'/'.join(parts[: index + 1])} is a file, not a folder."
            if last and not stat.S_ISREG(mode):
                return None, "There is a folder with this name."
        fd = os.open(current, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(MAX_DISK_BYTES + 1)
    except OSError as exc:
        return None, f"This path can't be used: {exc.strerror or exc}."
    if len(data) > MAX_DISK_BYTES:
        return data, "The file there is too large to replace from here."
    return data, None


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _to_bytes(content: str, disk: str | None) -> bytes:
    """What would be written: a file that uses Windows line endings
    throughout, or starts with a byte-order mark, keeps them, so a small
    change stays small."""
    if disk is not None:
        if "\r\n" in disk and disk.count("\r\n") == disk.count("\n") and "\r\n" not in content:
            content = content.replace("\n", "\r\n")
        if disk.startswith("\ufeff") and not content.startswith("\ufeff"):
            content = "\ufeff" + content
    return content.encode("utf-8", errors="surrogatepass")


def _runs_by_itself(path: str) -> bool:
    key = _key(path)
    return "/.github/workflows/" in f"/{key}" or not _RUNS_BY_ITSELF.isdisjoint(key.split("/"))


# --- review --------------------------------------------------------------


@dataclass
class _Item:
    view: ProposedFileView
    data: bytes


def _proposals(run: RunView) -> list[tuple[RunAgentView, ProposedFile]]:
    replies = [(agent, agent.result or "", has_files(agent.result or "")) for agent in run.agents]
    # Guess only for agents that were never told about the format: those of
    # an older run, and results a resumed run kept from one.
    older = not any(formatted for _, _, formatted in replies)
    return [
        (agent, file)
        for agent, text, formatted in replies
        for file in (guess_files(text) if not formatted and (older or agent.kept_from) else read_files(text))
    ]


def _crowded(run: RunView, root: Path) -> set[str]:
    """Agents given so much that some files may have been cut from their
    prompt (`agent_call.build_user_message` stops at a total size)."""
    results = {agent.agent_id: len(agent.result or "") for agent in run.agents}
    crowded: set[str] = set()
    for agent in run.agents:
        size = sum(results.get(dep, 0) for dep in agent.depends_on)
        for path in agent.file_fingerprints or {}:
            try:
                size += min((root / path).stat().st_size, MAX_FILE_CHARS)
            except (OSError, ValueError):
                continue
        if size > MAX_EMBEDDED_CHARS:
            crowded.add(agent.agent_id)
    return crowded


def _diff(path: str, before: str, after: str) -> str | None:
    old, new = before.splitlines(), after.splitlines()
    if max(len(old), len(new)) > MAX_DIFF_LINES:
        return None
    return "\n".join(difflib.unified_diff(old, new, f"a/{path}", f"b/{path}", lineterm=""))


def _line_counts(path: str, before: str | None, after: str) -> tuple[int | None, int | None]:
    """Lines added and removed going from `before` (None: no file) to
    `after`; None for both when they are too long to compare."""
    if before is None:
        return len(after.splitlines()), 0
    return _counts_of(_diff(path, before, after))


def _counts_of(diff: str | None) -> tuple[int | None, int | None]:
    if diff is None:
        return None, None
    lines = diff.split("\n")[2:]  # after the two file names
    return sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines)


def _syntax_problem(path: str, content: str) -> str | None:
    """Read, never run: a Python file that can't even be parsed."""
    if not path.endswith(".py"):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(content)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        line = getattr(exc, "lineno", None)
        return f"It isn't valid Python{f' (line {line})' if line else ''}, so it won't run."
    return None


def _built_on(run: RunView) -> dict[str, set[str]]:
    """For each agent, every agent whose work came before its own."""
    direct = {agent.agent_id: set(agent.depends_on) for agent in run.agents}
    before: dict[str, set[str]] = {}
    for agent_id in direct:
        seen: set[str] = set()
        todo = list(direct[agent_id])
        while todo:
            other = todo.pop()
            if other not in seen:
                seen.add(other)
                todo += direct.get(other, ())
        before[agent_id] = seen
    return before


def _item(agent: RunAgentView, file: ProposedFile, root: Path, *, crowded: bool, compare: bool, ours: str | None) -> _Item:
    """`ours` is the hash of the file as this run wrote it, if it did."""
    notes: list[str] = []
    refused = path_problem(file.path)
    disk, blocked = (None, None) if refused else look(root, file.path)
    refused = refused or blocked
    before = _text(disk) if disk is not None else None
    if refused is None and disk is not None and before is None:
        refused = "The file there isn't a text file."
    data = _to_bytes(file.content, before)
    diff = None

    if refused is not None:
        state, notes = "refused", [refused]
    elif not file.complete:
        state = "incomplete"
        notes.append("The agent's reply has no clear end for this file, so it may be incomplete.")
    elif disk is not None and (disk == data or disk.rstrip(b"\r\n") == data.rstrip(b"\r\n")):
        state = "same"
        notes.append("Already in the project.")
    else:
        state = "new" if disk is None else "changed"
    can_apply = state in ("new", "changed")
    # Not over something that changed after this run wrote it.
    overwrites_later_work = disk is not None and ours is not None and ours != content_hash(disk)
    added = removed = None

    if can_apply:
        if HIDDEN_SECRET.search(file.content):
            can_apply = False
            notes.append("A secret was hidden in this file when the run was saved, so it isn't the original.")
        if before is not None:
            written = data.decode("utf-8", errors="surrogatepass")
            diff = _diff(file.path, before, written) if compare else None
            added, removed = _counts_of(diff)
            if before.splitlines() == written.splitlines():
                notes.append("Only the line endings differ.")
            elif "\r\n" in before and "\r\n" not in written:
                notes.append("This changes the file's line endings.")
            if not os.access(root / file.path, os.W_OK):
                notes.append("The file there is read-only.")
            read = agent.file_fingerprints or {}
            written_by_run = ours is not None and ours == content_hash(disk or b"")
            if written_by_run:
                pass  # every agent's version of it is from this same run
            elif file.path not in read:
                notes.append("The agent didn't read the file that's there, so its version may lose content.")
            elif read[file.path] != content_hash(disk or b""):
                notes.append("The file changed since the agent read it.")
            if written_by_run:
                pass
            elif len(before) > MAX_FILE_CHARS:
                notes.append("The agent saw only the start of the file that's there, so its version may lose content.")
            elif crowded and file.path in read:
                notes.append("The agent was given a lot to read and may not have seen all of the file that's there.")
        elif (agent.file_fingerprints or {}).get(file.path) is not None:
            notes.append("The agent read this file, but it's gone now.")
        if before is None:
            added, removed = _line_counts(file.path, None, file.content)
        if file.guessed:
            notes.append("Guessed from the report: it may be only part of a file.")
        scanner = SecretScanner()
        scanner.text(file.content)
        kinds = sorted({finding.kind for finding in scanner.findings})
        if kinds:
            notes.append(f"It may contain a secret: {', '.join(kinds)}.")
        broken = _syntax_problem(file.path, file.content)
        if broken:
            notes.append(broken)
        if is_secret_path(file.path) and not is_template(file.path):
            notes.append("Files with this name often hold secrets.")
        if _runs_by_itself(file.path):
            notes.append("Other tools can run this file by themselves.")
    return _Item(
        ProposedFileView(
            path=file.path,
            agent_id=agent.agent_id,
            state=state,
            guessed=file.guessed,
            can_apply=can_apply,
            # New, or an update by an agent that read the file as it is now:
            # anything else has a note saying why it isn't.
            ticked=can_apply and not notes and not overwrites_later_work,
            notes=notes,
            content=file.content,
            diff=diff,
            added=added,
            removed=removed,
            content_hash=content_hash(file.content.encode("utf-8", errors="surrogatepass")),
            disk_hash=None if disk is None else content_hash(disk),
        ),
        data,
    )


def _items(run: RunView, root: Path, applied: list[AppliedFile], *, compare: bool = True) -> list[_Item]:
    """Every proposed file; without `compare`, no diffs are made."""
    crowded = _crowded(run, root)
    ours = {_key(file.path): file.after for file in applied}
    items = [
        _item(agent, file, root, crowded=agent.agent_id in crowded, compare=compare, ours=ours.get(_key(file.path)))
        for agent, file in _proposals(run)
    ]
    before = _built_on(run)

    def reasons(agent_id: str, path: str) -> str | None:
        text = next((agent.result for agent in run.agents if agent.agent_id == agent_id), None) or ""
        given = next((file.reason for file in read_files(text) if file.path == path), None)
        reason = given or described_change(text, path)
        return SecretScanner().text(reason) if reason else None

    by_path: dict[str, list[ProposedFileView]] = {}
    for item in items:
        by_path.setdefault(_key(item.view.path), []).append(item.view)
    for views in by_path.values():
        for view in views:
            view.also_from = [OtherVersion(agent_id=o.agent_id, path=o.path) for o in views if o is not view]
        if len(views) > 1:
            _settle_versions(views, before, reasons)
    # A path that is a file here and a folder there can't start ticked either.
    for view in (item.view for item in items):
        for parent in (p for p in _parents(view.path) if p in by_path):
            for clashing, other in ((view, by_path[parent][0]), *((v, view) for v in by_path[parent])):
                clashing.ticked = False
                note = f"Can't be written together with {other.path}: one is a folder of the other."
                if note not in clashing.notes:
                    clashing.notes.append(note)
    # In the order given, with the versions of one path together.
    order = {key: index for index, key in enumerate(by_path)}
    return sorted(items, key=lambda item: order[_key(item.view.path)])


def _settle_versions(
    views: list[ProposedFileView], before: dict[str, set[str]], reasons: Callable[[str, str], str | None]
) -> None:
    """Of several versions of one file, the one to use is the one whose
    agent had seen all the others. Without such a one (agents that worked
    side by side), the developer chooses."""
    for view in views:
        others = {other.agent_id for other in views if other is not view}
        usable = view.can_apply or view.state == "same"
        if usable and len({v.path for v in views}) == 1 and others <= before.get(view.agent_id, set()):
            view.replaces = sorted(others)
            because = reasons(view.agent_id, view.path)
            for version in views:
                version.replaced_because = because
            for other in views:
                if other is not view:
                    other.replaced_by, other.ticked = view.agent_id, False
            return
    for view in views:
        view.ticked = False


def _parents(path: str) -> list[str]:
    parts = _key(path).split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _ended_run(client: redis.Redis, run_id: str) -> RunView:
    run = Mirror(client).read_run(run_id)
    if run.status not in TERMINAL_STATUSES:
        raise FilesNotReadyError("This run hasn't ended yet. Review its files once it has.")
    return run


def _applied_view(root: Path, file: AppliedFile) -> AppliedFileView:
    data, problem = look(root, file.path) if path_problem(file.path) is None else (None, "refused")
    if data is not None:
        now = "unchanged" if content_hash(data) == file.after else "changed"
    else:
        now = "missing" if problem is None else "changed"
    return AppliedFileView(**file.model_dump(), now=now)


def review_files(client: redis.Redis, run_id: str, project_root: Path) -> FilesReview:
    """What the run proposes, compared with the project now. Writes nothing."""
    return _review(_ended_run(client, run_id), project_root.resolve(), Mirror(client).read_applied(run_id))


def list_changes(client: redis.Redis, run_id: str, project_root: Path) -> RunChanges:
    """The files this run wrote, against what is on disk now (Story 5.3)."""
    root = project_root.resolve()
    run = _ended_run(client, run_id)
    proposed: dict[str, set[str]] = {}
    for agent, file in _proposals(run):
        proposed.setdefault(_key(file.path), set()).add(agent.agent_id)
    before = _built_on(run)
    applied = Mirror(client).read_applied(run_id)
    changes = []
    for file in applied:
        if file.added is None and file.before is None:
            file = _counted_from_disk(root, file)
        corrected = proposed.get(_key(file.path), set()) & before.get(file.agent_id, set())
        changes.append(
            FileChange(
                **_applied_view(root, file).model_dump(),
                operation="created" if file.before is None else "modified",
                contributors=[file.agent_id, *sorted(corrected)],
            )
        )
    pending = [
        PendingChange(
            path=view.path,
            agent_id=view.agent_id,
            operation="create" if view.state == "new" else "modify",
            added=view.added,
            removed=view.removed,
        )
        for view in (item.view for item in _items(run, root, applied))
        # The latest version of each file. One this run already wrote is
        # listed above, whatever happened to it since.
        if view.can_apply and view.replaced_by is None and _key(view.path) not in {_key(file.path) for file in applied}
    ]
    return RunChanges(
        project_root=str(root),
        changes=sorted(changes, key=lambda change: change.path),
        pending=sorted(pending, key=lambda change: change.path),
    )


def _counted_from_disk(root: Path, file: AppliedFile) -> AppliedFile:
    """Lines of a file created before they were recorded, if it is still
    exactly what was written."""
    data, problem = look(root, file.path) if path_problem(file.path) is None else (None, "refused")
    text = _text(data) if data is not None and problem is None and content_hash(data) == file.after else None
    if text is None:
        return file
    return file.model_copy(update={"added": len(text.splitlines()), "removed": 0})


# Standard top-level directories that are commonly added cleanly to an
# existing repo without being a suspicious parallel package layout.
_EXPECTED_NEW_TOP_DIRS = frozenset({"tests", "test", "docs", ".github"})
_IGNORED_EXISTING_DIRS = frozenset(
    {".git", ".claude", "node_modules", "__pycache__", ".venv", "venv", OUTPUT_DIR_NAME}
)


def _new_top_level_dirs(root: Path, views: list[ProposedFileView]) -> list[str]:
    """Brand-new top-level directories proposed inside an existing project
    (one that already has top-level directories of its own)."""
    try:
        existing_dirs = {
            _key(entry.name)
            for entry in root.iterdir()
            if entry.is_dir() and _key(entry.name) not in _IGNORED_EXISTING_DIRS
        }
    except OSError:
        return []
    if not existing_dirs:
        return []
    found: dict[str, str] = {}
    for view in views:
        if not view.can_apply or view.state != "new" or view.replaced_by is not None:
            continue
        if "/" not in view.path:
            continue
        top = view.path.split("/", 1)[0]
        key = _key(top)
        if key not in existing_dirs and key not in _EXPECTED_NEW_TOP_DIRS:
            found.setdefault(key, top)
    return sorted(found.values(), key=str.casefold)


def _review(run: RunView, root: Path, applied: list[AppliedFile]) -> FilesReview:
    views = [item.view for item in _items(run, root, applied)]
    return FilesReview(
        project_root=str(root),
        files=views,
        applied=[_applied_view(root, file) for file in applied],
        new_top_level_dirs=_new_top_level_dirs(root, views),
    )


# --- writing -------------------------------------------------------------


def _check_clashes(paths: list[str]) -> None:
    seen: dict[str, str] = {}
    for path in paths:
        other = seen.get(_key(path))
        if other == path:
            raise FileNotAllowedError(f"Choose one version of {path}: more than one was ticked.")
        if other is not None:
            raise FileNotAllowedError(f"{other} and {path} can't both be written: many disks treat them as one file.")
        seen[_key(path)] = path
    for path in paths:
        for parent in _parents(path):
            if parent in seen:
                raise FileNotAllowedError(f"{seen[parent]} and {path} can't both be written: one is a folder of the other.")


@dataclass
class _Writer:
    """Writes files so that `put_back` undoes all of it."""

    root: Path
    folders: list[Path] = field(default_factory=list)
    temporary: list[Path] = field(default_factory=list)
    # Each written path, the hash of what was written, and the file that was
    # there, kept beside it under another name: None for a new file.
    written: list[tuple[str, str, Path | None]] = field(default_factory=list)

    def _make_folders(self, target: Path) -> None:
        missing = []
        folder = target.parent
        while folder != self.root and not folder.exists():
            missing.append(folder)
            folder = folder.parent
        for folder in reversed(missing):
            folder.mkdir()
            self.folders.append(folder)

    def _temporary(self, target: Path) -> Path:
        temporary = target.with_name(f".{uuid.uuid4().hex}.tmp")
        self.temporary.append(temporary)
        return temporary

    def _stage(self, target: Path, data: bytes, mode: int | None) -> Path:
        temporary = self._temporary(target)
        # "x" never follows or overwrites anything already there.
        with temporary.open("xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        return temporary

    def _keep(self, target: Path, data: bytes, mode: int) -> Path:
        """Keep the file that is about to be replaced. A second name for it
        costs no disk space, so a full disk can't stop it being put back."""
        kept = self._temporary(target)
        try:
            os.link(target, kept, follow_symlinks=False)
        except (OSError, NotImplementedError):
            self.temporary.remove(kept)
            return self._stage(target, data, mode)
        return kept

    def _check(self, item: _Item) -> tuple[bytes, int] | None:
        """What is there now, if it is still what was reviewed."""
        disk, problem = look(self.root, item.view.path)
        if problem is not None or (None if disk is None else content_hash(disk)) != item.view.disk_hash:
            raise FilesChangedError(CHANGED_MESSAGE)
        if disk is None:
            return None
        try:
            return disk, stat.S_IMODE(os.lstat(self.root / item.view.path).st_mode)
        except FileNotFoundError:
            raise FilesChangedError(CHANGED_MESSAGE) from None

    def write(self, files: list[_Item]) -> None:
        staged: list[tuple[_Item, Path, Path]] = []
        for item in files:
            target = self.root / item.view.path
            there = self._check(item)
            self._make_folders(target)
            staged.append((item, target, self._stage(target, item.data, there[1] if there else None)))
        for item, target, temporary in staged:
            # Again, right before it is replaced.
            there = self._check(item)
            kept = self._keep(target, *there) if there else None
            os.replace(temporary, target)
            self.written.append((item.view.path, content_hash(item.data), kept))

    def put_back(self) -> list[str]:
        """Undo every write; returns the paths that couldn't be put back."""
        failed: list[str] = []
        for path, written, kept in reversed(self.written):
            target = self.root / path
            disk, problem = look(self.root, path)
            if problem is not None or disk is None or content_hash(disk) != written:
                # Someone changed it meanwhile: theirs stays.
                failed.append(path)
                continue
            try:
                if kept is None:
                    target.unlink()
                else:
                    os.replace(kept, target)
            except OSError:
                logger.exception("could not put back %s", path)
                failed.append(path)
        self.clean()
        for folder in reversed(self.folders):
            try:
                folder.rmdir()
            except OSError:
                pass  # something else is in it now
        return failed

    def clean(self) -> None:
        for temporary in self.temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("could not remove %s", temporary)


def _chosen(items: list[_Item], choices: list[FileChoice]) -> list[_Item]:
    by_id = {(item.view.agent_id, item.view.path): item for item in items}
    chosen: list[_Item] = []
    for choice in choices:
        problem = path_problem(choice.path)
        if problem is not None:
            raise FileNotAllowedError(f"{choice.path or 'A file'} can't be written. {problem}")
        item = by_id.get((choice.agent_id, choice.path))
        if item is None:
            raise FilesChangedError(CHANGED_MESSAGE)
        if (item.view.content_hash, item.view.disk_hash) != (choice.content_hash, choice.disk_hash):
            raise FilesChangedError(CHANGED_MESSAGE)
        if not item.view.can_apply:
            raise FileNotAllowedError(f"{choice.path} can't be written. {' '.join(item.view.notes)}")
        chosen.append(item)
    _check_clashes([item.view.path for item in chosen])
    return chosen


def apply_files(
    client: redis.Redis,
    run_id: str,
    project_root: Path,
    choices: list[FileChoice],
    *,
    now: Callable[[], str] = utc_now,
) -> FilesReview:
    """Write the chosen files, all or none, and return the new review."""
    root = project_root.resolve()
    mirror = Mirror(client)
    with apply_lock:
        run = _ended_run(client, run_id)
        previous = mirror.read_applied(run_id)
        chosen = _chosen(_items(run, root, previous, compare=False), choices)
        at = now()
        applied = {_key(file.path): file for file in previous}
        for item in chosen:
            view = item.view
            earlier = applied.get(_key(view.path))
            follows = earlier is not None and earlier.after == view.disk_hash
            disk = look(root, view.path)[0]
            added, removed = _line_counts(
                view.path, None if disk is None else _text(disk), item.data.decode("utf-8", errors="surrogatepass")
            )
            if follows and earlier.before is None:
                # Still a new file: all its lines are this run's.
                added, removed = len(view.content.splitlines()), 0
            elif follows:
                known = None not in (added, removed, earlier.added, earlier.removed)
                added, removed = (added + earlier.added, removed + earlier.removed) if known else (None, None)
            applied[_key(view.path)] = AppliedFile(
                path=view.path,
                agent_id=view.agent_id,
                # Written twice: what was there before the run's first write.
                before=earlier.before if follows else view.disk_hash,
                after=content_hash(item.data),
                at=at,
                added=added,
                removed=removed,
            )
        writer = _Writer(root)
        try:
            writer.write(chosen)
            mirror.write_applied(run_id, list(applied.values()))
        except BaseException as exc:
            failed = writer.put_back()
            if isinstance(exc, StoreUnavailableError):
                # It may have been stored though the answer was lost.
                try:
                    mirror.write_applied(run_id, previous)
                except StoreUnavailableError:
                    logger.warning("could not restore the list of files written from run %s", run_id)
            if failed:
                raise FilesWriteFailedError(
                    f"Writing the files failed, and these weren't put back: {', '.join(failed)}. Check them by hand."
                ) from exc
            if isinstance(exc, OSError):
                raise FilesWriteFailedError(
                    f"The files couldn't be written: {exc.strerror or exc}. The project is as it was."
                ) from exc
            raise
        writer.clean()
    # From what is known now: the files are written, whatever Redis does next.
    return _review(run, root, list(applied.values()))
