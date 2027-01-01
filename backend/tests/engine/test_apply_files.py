"""Story 6.1: review the proposed files and write the approved ones."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engine import apply_files as module
from engine.agent_call import fingerprint
from engine.apply_files import CHANGED_MESSAGE, apply_files, path_problem, review_files
from engine.errors import (
    FileNotAllowedError,
    FilesChangedError,
    FilesNotReadyError,
    FilesWriteFailedError,
    StoreUnavailableError,
)
from engine.mirror import Mirror
from engine.models import FileChoice
from engine.secret_scan import SecretScanner
from gateway.main import app, get_claude_dir

from .conftest import agent, blueprint
from .test_proposed_files import block

R = "a" * 32


def _run(redis_client, root: Path, results: dict[str, str], *, read: dict[str, list[str]] | None = None, status="completed"):
    mirror = Mirror(redis_client)
    plan = blueprint([agent(a, parent_id=None) for a in results])
    mirror.provision_run(R, "p", plan, "claude-x", None, plan=plan, project_root=str(root.resolve()))
    for name, result in results.items():
        prints = {path: fingerprint(root, path) for path in (read or {}).get(name, [])}
        mirror.write_node(R, name, status="completed", result=result, file_fingerprints=json.dumps(prints))
    mirror.write_run(R, status=status)


def _choice(view) -> FileChoice:
    return FileChoice(path=view.path, agent_id=view.agent_id, content_hash=view.content_hash, disk_hash=view.disk_hash)


def _only(redis_client, root: Path):
    (view,) = review_files(redis_client, R, root).files
    return view


def _apply(redis_client, root: Path, *views):
    return apply_files(redis_client, R, root, [_choice(v) for v in views])


def _tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".claude" not in p.parts)


# --- review and write -------------------------------------------------------


def test_new_files_start_ticked_and_only_the_chosen_are_written(fake_redis, project_root) -> None:
    before = _tree(project_root)
    _run(fake_redis, project_root, {"w": f"{block('src/app/main.py', 'x = 1')}\n{block('b.txt', 'no')}"})
    review = review_files(fake_redis, R, project_root)
    assert [(f.path, f.state, f.ticked, f.can_apply, f.notes) for f in review.files] == [
        ("src/app/main.py", "new", True, True, []), ("b.txt", "new", True, True, []),
    ]
    assert _tree(project_root) == before and review.applied == []

    assert not Mirror(fake_redis).read_run(R).files_written
    after = _apply(fake_redis, project_root, review.files[0])
    assert Mirror(fake_redis).read_run(R).files_written

    assert (project_root / "src/app/main.py").read_text() == "x = 1\n"
    assert _tree(project_root) == sorted([*before, "src", "src/app", "src/app/main.py"])
    assert [(f.path, f.agent_id, f.before, f.now) for f in after.applied] == [("src/app/main.py", "w", None, "unchanged")]
    assert [f.state for f in after.files] == ["same", "new"]


def test_reopening_shows_what_was_written_and_what_changed_since(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": f"{block('a.txt', 'a')}\n{block('b.txt', 'b')}\n{block('c.txt', 'c')}"})
    _apply(fake_redis, project_root, *review_files(fake_redis, R, project_root).files)
    (project_root / "b.txt").write_text("mine")
    (project_root / "c.txt").unlink()
    applied = review_files(fake_redis, R, project_root).applied
    assert [(f.path, f.now) for f in applied] == [("a.txt", "unchanged"), ("b.txt", "changed"), ("c.txt", "missing")]


def test_a_change_the_agent_read_starts_ticked_with_its_lines_and_keeps_permissions(fake_redis, project_root) -> None:
    target = project_root / "run.py"
    target.write_text("one\ntwo\n")
    target.chmod(0o755)
    _run(fake_redis, project_root, {"w": block("run.py", "one\nTWO")}, read={"w": ["run.py"]})
    view = _only(fake_redis, project_root)
    assert (view.state, view.ticked, view.can_apply, view.notes) == ("changed", True, True, [])
    assert (view.added, view.removed) == (1, 1)
    assert "-two" in view.diff and "+TWO" in view.diff
    old = view.disk_hash
    after = _apply(fake_redis, project_root, view)
    assert target.read_text() == "one\nTWO\n" and stat.S_IMODE(target.stat().st_mode) == 0o755
    assert after.applied[0].before == old


def test_a_change_starts_unticked_unless_the_agent_read_the_file_as_it_is(fake_redis, project_root) -> None:
    (project_root / "a.txt").write_text("one\n")
    _run(fake_redis, project_root, {"w": block("a.txt", "two")})
    unread = _only(fake_redis, project_root)
    assert not unread.ticked and "didn't read" in unread.notes[0]
    _run(fake_redis, project_root, {"w": block("a.txt", "two")}, read={"w": ["a.txt"]})
    assert _only(fake_redis, project_root).ticked
    (project_root / "a.txt").write_text("mine\n")
    stale = _only(fake_redis, project_root)
    assert not stale.ticked and stale.notes == ["The file changed since the agent read it."]
    # Written, then put back to what the agent read: the developer's choice.
    (project_root / "a.txt").write_text("one\n")
    _apply(fake_redis, project_root, _only(fake_redis, project_root))
    (project_root / "a.txt").write_text("one\n")
    assert not _only(fake_redis, project_root).ticked


def test_windows_line_endings_are_kept(fake_redis, project_root) -> None:
    (project_root / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    _run(fake_redis, project_root, {"w": block("a.txt", "one\n2")})
    _apply(fake_redis, project_root, _only(fake_redis, project_root))
    assert (project_root / "a.txt").read_bytes() == b"one\r\n2\r\n"


def test_two_agents_one_path_is_a_choice(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": block("a.py", "1"), "v": block("a.py", "2")})
    views = review_files(fake_redis, R, project_root).files
    assert [(f.agent_id, [o.agent_id for o in f.also_from], f.ticked, f.can_apply) for f in views] == [
        ("w", ["v"], False, True), ("v", ["w"], False, True),
    ]
    with pytest.raises(FileNotAllowedError, match="one version of a.py"):
        _apply(fake_redis, project_root, *views)
    assert not (project_root / "a.py").exists()
    _apply(fake_redis, project_root, views[1])
    assert (project_root / "a.py").read_text() == "2\n"


def test_versions_of_one_path_are_listed_together(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": f"{block('z.md', '1')}\n{block('b.py', 'x')}", "v": block("z.md", "2")})
    views = review_files(fake_redis, R, project_root).files
    assert [(f.path, f.agent_id) for f in views] == [("z.md", "w"), ("z.md", "v"), ("b.py", "w")]


def test_an_incomplete_file_cant_be_written(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": "@@file: a.py\n```\nx"})
    view = _only(fake_redis, project_root)
    assert (view.state, view.can_apply, view.ticked) == ("incomplete", False, False)
    with pytest.raises(FileNotAllowedError, match="no clear end for this file"):
        _apply(fake_redis, project_root, view)


def test_warnings_about_the_file_thats_there(fake_redis, project_root, monkeypatch) -> None:
    target = project_root / "a.txt"
    target.write_text("one\n")
    _run(fake_redis, project_root, {"w": block("a.txt", "new")})
    assert any("didn't read" in n for n in _only(fake_redis, project_root).notes)

    _run(fake_redis, project_root, {"w": block("a.txt", "new")}, read={"w": ["a.txt"]})
    assert _only(fake_redis, project_root).notes == []
    monkeypatch.setattr(module, "MAX_FILE_CHARS", 2)
    assert any("only the start" in n for n in _only(fake_redis, project_root).notes)
    monkeypatch.undo()
    target.write_text("edited\n")
    assert any("changed since the agent read it" in n for n in _only(fake_redis, project_root).notes)
    target.unlink()
    view = _only(fake_redis, project_root)
    assert view.state == "new" and not view.ticked and any("gone now" in n for n in view.notes)


def test_a_change_after_the_review_writes_nothing(fake_redis, project_root) -> None:
    (project_root / "b.txt").write_text("old\n")
    _run(fake_redis, project_root, {"w": f"{block('a.txt', 'a')}\n{block('b.txt', 'b')}"})
    views = review_files(fake_redis, R, project_root).files
    (project_root / "b.txt").write_text("edited\n")
    with pytest.raises(FilesChangedError):
        _apply(fake_redis, project_root, *views)
    assert not (project_root / "a.txt").exists() and (project_root / "b.txt").read_text() == "edited\n"

    Mirror(fake_redis).write_node(R, "w", result=block("a.txt", "other"))
    with pytest.raises(FilesChangedError):
        _apply(fake_redis, project_root, views[0])
    assert not (project_root / "a.txt").exists()


def test_a_change_just_before_the_write_is_caught_and_undone(fake_redis, project_root, monkeypatch) -> None:
    _run(fake_redis, project_root, {"w": f"{block('d/a.txt', 'a')}\n{block('b.txt', 'b')}"})
    views = review_files(fake_redis, R, project_root).files
    real = os.replace

    def replace(src, dst):
        real(src, dst)
        if Path(dst).name == "a.txt":
            (project_root / "b.txt").write_text("someone else")

    monkeypatch.setattr(module.os, "replace", replace)
    with pytest.raises(FilesChangedError):
        _apply(fake_redis, project_root, *views)
    assert (project_root / "b.txt").read_text() == "someone else"
    assert not (project_root / "d").exists()


@pytest.mark.parametrize(
    "path",
    ["", "/etc/passwd", "~/x", "../x", "a/../../x", "a//b", "./a/./b", "a\\b", "C:/x", "a/b.", "a\x00b", "a\u200cb",
     ".git/hooks/pre-commit", "sub/.GIT/config", ".claude/settings.json", ".Claude/x", ".mcp.json", ".MCP.json",
     "ai-agent-wrapper-output/runs/x", "x" * 500],
)
def test_unsafe_paths_are_refused(fake_redis, project_root, path) -> None:
    assert path_problem(path) is not None
    with pytest.raises(FileNotAllowedError):
        _run(fake_redis, project_root, {"w": "nothing"})
        apply_files(fake_redis, R, project_root, [FileChoice(path=path, agent_id="w", content_hash="x", disk_hash=None)])


def test_refused_paths_are_shown_not_hidden(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": f"{block('../x', 'a')}\n{block('.git/config', 'b')}"})
    views = review_files(fake_redis, R, project_root).files
    assert [(v.state, v.can_apply, len(v.notes)) for v in views] == [("refused", False, 1)] * 2


def test_links_folders_and_binaries_are_refused(fake_redis, project_root, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_text("safe")
    (project_root / "link").symlink_to(outside)
    (project_root / "l.txt").symlink_to(outside / "f.txt")
    (project_root / "dir").mkdir()
    (project_root / "file").write_text("x")
    (project_root / "bin").write_bytes(b"\x00\x01")
    paths = ["link/f.txt", "l.txt", "dir", "file/x", "bin"]
    _run(fake_redis, project_root, {"w": "\n".join(block(p, "evil") for p in paths)})
    views = review_files(fake_redis, R, project_root).files
    assert [v.state for v in views] == ["refused"] * 5
    for view in views:
        with pytest.raises((FileNotAllowedError, FilesChangedError)):
            _apply(fake_redis, project_root, view)
    assert (outside / "f.txt").read_text() == "safe"


def test_paths_that_clash_cant_be_written_together(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": "\n".join(block(p, "x") for p in ("App.py", "app.py", "a", "a/b"))})
    views = {v.path: v for v in review_files(fake_redis, R, project_root).files}
    assert not any(v.ticked for v in views.values())
    assert "together with a/b" in views["a"].notes[0] and "together with a:" in views["a/b"].notes[0]
    assert [(o.agent_id, o.path) for o in views["App.py"].also_from] == [("w", "app.py")]
    for pair in (("App.py", "app.py"), ("a", "a/b")):
        with pytest.raises(FileNotAllowedError) as raised:
            _apply(fake_redis, project_root, *(views[p] for p in pair))
        assert all(p in str(raised.value) for p in pair)


def test_likely_secrets_start_unticked_without_being_repeated(fake_redis, project_root) -> None:
    token = "ghp_" + "a1B2" * 9
    _run(fake_redis, project_root, {"w": f"{block('a.py', f'T = {token!r}')}\n{block('.env', 'X=1')}\n{block('.github/workflows/ci.yml', 'on: push')}"})
    views = review_files(fake_redis, R, project_root).files
    assert [(v.can_apply, v.ticked) for v in views] == [(True, False)] * 3
    assert "GitHub token" in views[0].notes[0] and token not in " ".join(views[0].notes)


def test_a_secret_hidden_on_save_cant_be_written(fake_redis, project_root) -> None:
    hidden = SecretScanner().text("T = 'ghp_" + "a1B2" * 9 + "'")
    assert "ghp_" not in hidden
    _run(fake_redis, project_root, {"w": block("a.py", hidden)})
    view = _only(fake_redis, project_root)
    assert not view.can_apply and "secret was hidden" in view.notes[0]


def test_an_identical_file_has_nothing_to_do(fake_redis, project_root) -> None:
    (project_root / "a.txt").write_text("same")
    _run(fake_redis, project_root, {"w": block("a.txt", "same")})
    view = _only(fake_redis, project_root)
    assert (view.state, view.can_apply, view.diff) == ("same", False, None)


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_a_failed_write_puts_everything_back(fake_redis, project_root, monkeypatch, fail_at) -> None:
    (project_root / "old.txt").write_text("old\n")
    (project_root / "old.txt").chmod(0o755)
    before = _tree(project_root)
    _run(fake_redis, project_root, {"w": f"{block('old.txt', 'new')}\n{block('n/e/w.txt', 'w')}\n{block('z.txt', 'z')}"})
    views = review_files(fake_redis, R, project_root).files
    real, count = os.replace, 0

    def replace(src, dst):
        nonlocal count
        count += 1
        if count == fail_at:
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(module.os, "replace", replace)
    with pytest.raises(FilesWriteFailedError, match="No space left on device.*as it was"):
        _apply(fake_redis, project_root, *views)
    assert _tree(project_root) == before and (project_root / "old.txt").read_text() == "old\n"
    assert stat.S_IMODE((project_root / "old.txt").stat().st_mode) == 0o755
    assert Mirror(fake_redis).read_applied(R) == []


@pytest.mark.parametrize("broken", ["fsync", "mkdir", "link"])
def test_failures_before_the_replace(fake_redis, project_root, monkeypatch, broken) -> None:
    (project_root / "old.txt").write_text("old\n")
    before = _tree(project_root)
    _run(fake_redis, project_root, {"w": f"{block('old.txt', 'new')}\n{block('n/w.txt', 'w')}"})
    views = review_files(fake_redis, R, project_root).files

    def fail(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path if broken == "mkdir" else module.os, broken, fail)
    if broken == "link":
        # A disk without hard links: a copy is kept instead.
        _apply(fake_redis, project_root, *views)
        assert (project_root / "old.txt").read_text() == "new\n"
        assert not [p for p in _tree(project_root) if p.endswith(".tmp")]
        return
    with pytest.raises(FilesWriteFailedError, match="as it was"):
        _apply(fake_redis, project_root, *views)
    assert _tree(project_root) == before and (project_root / "old.txt").read_text() == "old\n"


def test_putting_back_never_overwrites_someone_elses_edit(fake_redis, project_root, monkeypatch) -> None:
    (project_root / "old.txt").write_text("old\n")
    _run(fake_redis, project_root, {"w": f"{block('old.txt', 'new')}\n{block('z.txt', 'z')}"})
    views = review_files(fake_redis, R, project_root).files
    real = os.replace

    def replace(src, dst):
        if Path(dst).name == "z.txt":
            (project_root / "old.txt").write_text("my edit")
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(module.os, "replace", replace)
    with pytest.raises(FilesWriteFailedError, match="old.txt"):
        _apply(fake_redis, project_root, *views)
    assert (project_root / "old.txt").read_text() == "my edit"


def test_a_folder_swapped_for_a_link_stops_the_write(fake_redis, project_root, tmp_path, monkeypatch) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project_root / "d").mkdir()
    _run(fake_redis, project_root, {"w": f"{block('a.txt', 'a')}\n{block('d/b.txt', 'b')}"})
    views = review_files(fake_redis, R, project_root).files
    real = os.replace

    def replace(src, dst):
        real(src, dst)
        if Path(dst).name == "a.txt":
            (project_root / "d").rename(project_root / "moved")
            (project_root / "d").symlink_to(outside)

    monkeypatch.setattr(module.os, "replace", replace)
    with pytest.raises(FilesChangedError):
        _apply(fake_redis, project_root, *views)
    assert list(outside.iterdir()) == [] and not (project_root / "a.txt").exists()


def test_writing_in_two_goes_keeps_both_records_and_the_first_original(fake_redis, project_root) -> None:
    (project_root / "a.txt").write_text("mine\n")
    _run(fake_redis, project_root, {"w": f"{block('a.txt', '1')}\n{block('b.txt', 'b')}"})
    a, b = review_files(fake_redis, R, project_root).files
    _apply(fake_redis, project_root, a)
    _apply(fake_redis, project_root, b)
    Mirror(fake_redis).write_node(R, "w", result=block("a.txt", "2"))
    _apply(fake_redis, project_root, _only(fake_redis, project_root))
    records = {f.path: f for f in review_files(fake_redis, R, project_root).applied}
    assert set(records) == {"a.txt", "b.txt"}
    assert records["a.txt"].before == a.disk_hash and records["a.txt"].now == "unchanged"


def test_a_lost_answer_from_redis_leaves_no_false_record(fake_redis, project_root, monkeypatch) -> None:
    _run(fake_redis, project_root, {"w": block("a.txt", "a")})
    view = _only(fake_redis, project_root)
    real, calls = Mirror.write_applied, []

    def stored_but_lost(self, run_id, files):
        real(self, run_id, files)
        calls.append(files)
        if len(calls) == 1:
            raise StoreUnavailableError("timed out")

    monkeypatch.setattr(Mirror, "write_applied", stored_but_lost)
    with pytest.raises(StoreUnavailableError):
        _apply(fake_redis, project_root, view)
    assert not (project_root / "a.txt").exists() and Mirror(fake_redis).read_applied(R) == []


def test_a_large_file_is_never_replaced(fake_redis, project_root, monkeypatch) -> None:
    (project_root / "a.txt").write_text("a long file")
    monkeypatch.setattr(module, "MAX_DISK_BYTES", 4)
    _run(fake_redis, project_root, {"w": block("a.txt", "x")})
    view = _only(fake_redis, project_root)
    assert view.state == "refused" and not view.can_apply and "too large" in view.notes[0]


def test_files_that_run_by_themselves_are_flagged_anywhere(fake_redis, project_root) -> None:
    paths = ("web/.vscode/tasks.json", "app/.envrc", ".github/workflows/ci.yml", "docs/workflows/x.md", ".envrc.example")
    _run(fake_redis, project_root, {"w": "\n".join(block(p, "x") for p in paths)})
    flagged = [any("run this file" in n for n in v.notes) for v in review_files(fake_redis, R, project_root).files]
    assert flagged == [True, True, True, False, False]


def test_line_endings_byte_order_marks_and_read_only_files(fake_redis, project_root) -> None:
    (project_root / "mixed.txt").write_bytes(b"a\r\nb\n")
    (project_root / "bom.txt").write_bytes(b"\xef\xbb\xbfone\n")
    (project_root / "ro.txt").write_text("x\n")
    (project_root / "ro.txt").chmod(0o444)
    names = ["mixed.txt", "bom.txt", "ro.txt"]
    _run(fake_redis, project_root, {"w": f"{block('mixed.txt', 'a{0}b'.format(chr(10)))}\n{block('bom.txt', 'two')}\n{block('ro.txt', 'y')}"}, read={"w": names})
    mixed, bom, read_only = review_files(fake_redis, R, project_root).files
    assert mixed.notes == ["Only the line endings differ."] and bom.notes == []
    assert read_only.notes == ["The file there is read-only."]
    _apply(fake_redis, project_root, mixed, bom)
    assert (project_root / "mixed.txt").read_bytes() == b"a\nb\n"
    assert (project_root / "bom.txt").read_bytes() == b"\xef\xbb\xbftwo\n"


def test_an_agent_given_too_much_to_read_gets_a_warning(fake_redis, project_root, monkeypatch) -> None:
    (project_root / "a.txt").write_text("one two three\n")
    _run(fake_redis, project_root, {"w": block("a.txt", "x")}, read={"w": ["a.txt"]})
    assert _only(fake_redis, project_root).notes == []
    monkeypatch.setattr(module, "MAX_EMBEDDED_CHARS", 5)
    assert "may not have seen all" in _only(fake_redis, project_root).notes[0]


def test_it_says_which_files_couldnt_be_put_back(fake_redis, project_root, monkeypatch) -> None:
    (project_root / "old.txt").write_text("old\n")
    _run(fake_redis, project_root, {"w": f"{block('old.txt', 'new')}\n{block('z.txt', 'z')}"})
    views = review_files(fake_redis, R, project_root).files
    real, count = os.replace, 0

    def replace(src, dst):
        nonlocal count
        count += 1
        if count > 1:
            raise OSError(5, "Input/output error")
        real(src, dst)

    monkeypatch.setattr(module.os, "replace", replace)
    with pytest.raises(FilesWriteFailedError, match="weren't put back: old.txt"):
        _apply(fake_redis, project_root, *views)


def test_files_are_put_back_when_the_run_cant_record_them(fake_redis, project_root, monkeypatch) -> None:
    before = _tree(project_root)
    _run(fake_redis, project_root, {"w": block("d/a.txt", "a")})

    def fail(*_args, **_kw):
        raise RuntimeError("redis is down")

    monkeypatch.setattr(Mirror, "write_applied", fail)
    with pytest.raises(RuntimeError, match="redis is down"):
        _apply(fake_redis, project_root, _only(fake_redis, project_root))
    assert _tree(project_root) == before


def test_an_older_run_offers_guesses_unticked(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": "### `a.py`\n```python\nx\n```"})
    view = _only(fake_redis, project_root)
    assert view.guessed and view.can_apply and not view.ticked and "Guessed" in view.notes[0]
    # One agent using the format means the run knew it: no guesses then.
    _run(fake_redis, project_root, {"w": "### `a.py`\n```python\nx\n```", "v": block("b.py", "y")})
    assert _only(fake_redis, project_root).path == "b.py"
    # A resumed run keeps results from the older one: those are still guessed.
    Mirror(fake_redis).write_node(R, "w", kept_from="b" * 32)
    assert [f.path for f in review_files(fake_redis, R, project_root).files] == ["a.py", "b.py"]


def test_a_long_file_has_no_diff(fake_redis, project_root, monkeypatch) -> None:
    monkeypatch.setattr(module, "MAX_DIFF_LINES", 2)
    (project_root / "a.txt").write_text("1\n2\n3\n")
    _run(fake_redis, project_root, {"w": block("a.txt", "x")})
    view = _only(fake_redis, project_root)
    assert view.state == "changed" and view.diff is None


def test_a_run_in_progress_has_no_review(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": block("a.py", "x")}, status="executing")
    with pytest.raises(FilesNotReadyError):
        review_files(fake_redis, R, project_root)


# --- endpoints --------------------------------------------------------------


def _body(view: dict) -> dict:
    return {"files": [{k: view[k] for k in ("path", "agent_id", "content_hash", "disk_hash")}]}


def test_the_endpoints_write_to_the_runs_own_project(fake_redis, project_root) -> None:
    api = TestClient(app, base_url="http://localhost:8000")
    _run(fake_redis, project_root, {"w": block("a.py", "x")})
    view = api.get(f"/api/runs/{R}/files").json()["files"][0]
    done = api.post(f"/api/runs/{R}/files", json=_body(view), headers={"origin": "http://localhost:3000"})
    assert done.status_code == 200 and done.json()["applied"][0]["path"] == "a.py"
    assert (project_root / "a.py").read_text() == "x\n"
    again = api.post(f"/api/runs/{R}/files", json=_body(view))
    assert (again.status_code, again.json()["message"]) == (409, CHANGED_MESSAGE)
    unsafe = api.post(f"/api/runs/{R}/files", json=_body({**view, "path": "../a.py"}))
    assert (unsafe.status_code, unsafe.json()["error_code"]) == (400, "files.not_allowed")
    assert api.post(f"/api/runs/{R}/files", json={"files": []}).status_code == 422


def test_the_endpoint_names_what_went_wrong(fake_redis, project_root, monkeypatch) -> None:
    api = TestClient(app, base_url="http://localhost:8000")
    _run(fake_redis, project_root, {"w": block("a.py", "x")})
    body = _body(api.get(f"/api/runs/{R}/files").json()["files"][0])

    def fail(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module.os, "replace", fail)
    failed = api.post(f"/api/runs/{R}/files", json=body)
    assert (failed.status_code, failed.json()["error_code"]) == (500, "files.write_failed")
    assert "No space left on device" in failed.json()["message"]
    Mirror(fake_redis).write_run(R, status="executing")
    early = api.get(f"/api/runs/{R}/files")
    assert (early.status_code, early.json()["error_code"]) == (409, "files.not_ready")


def test_files_go_to_the_runs_project_not_the_open_one(fake_redis, project_root, tmp_path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _run(fake_redis, other, {"w": block("a.py", "x")})
    api = TestClient(app, base_url="http://localhost:8000")
    app.dependency_overrides[get_claude_dir] = lambda: project_root / ".claude"
    try:
        view = api.get(f"/api/runs/{R}/files").json()["files"][0]
        assert api.post(f"/api/runs/{R}/files", json=_body(view)).status_code == 200
    finally:
        app.dependency_overrides.pop(get_claude_dir, None)
    assert (other / "a.py").exists() and not (project_root / "a.py").exists()


def test_other_websites_cant_write_files(fake_redis, project_root) -> None:
    api = TestClient(app, base_url="http://localhost:8000")
    _run(fake_redis, project_root, {"w": block("a.py", "x")})
    body = json.dumps(_body(api.get(f"/api/runs/{R}/files").json()["files"][0]))
    kind = {"content-type": "application/json"}
    for headers, status in (
        ({"content-type": "text/plain"}, 415),
        ({**kind, "origin": "https://evil.example"}, 403),
        ({**kind, "host": "evil.example"}, 403),
    ):
        assert api.post(f"/api/runs/{R}/files", content=body, headers=headers).status_code == status
    assert api.get(f"/api/runs/{R}/files", headers={"host": "evil.example"}).status_code == 403
    assert not (project_root / "a.py").exists()
