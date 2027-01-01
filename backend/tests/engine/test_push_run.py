"""Story 6.2: commit a run's files and push them. Real git with local bare
repos; `gh` is a fake script on PATH, and GitHub addresses are redirected to
a local folder, so nothing ever reaches GitHub."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engine import push_run as module
from engine.apply_files import apply_files, review_files
from engine.errors import FilesChangedError, PushFailedError, PushRefusedError, StoreUnavailableError
from engine.mirror import Mirror
from engine.models import FileChoice, PushFileChoice, PushRequest
from engine.push_run import preview_push, push_run
from engine.saved_runs import save_run
from gateway.main import app

from .conftest import agent, blueprint
from .test_proposed_files import block

R = "a" * 32

FAKE_GH = """#!/bin/sh
echo "$@" >> "$FAKE_GH/calls"
case "$1 $2" in
  "auth status")
    [ -f "$FAKE_GH/signed_out" ] && { echo "You are not logged into any GitHub hosts." >&2; exit 1; }
    cat "$FAKE_GH/status" ;;
  "config get") cat "$FAKE_GH/protocol" 2>/dev/null || echo https ;;
  "repo create")
    [ -d "$FAKE_GH/hub/$3.git" ] && { echo "GraphQL: Name already exists on this account" >&2; exit 1; }
    git init -q --bare "$FAKE_GH/hub/$3.git" && echo "https://github.com/$3" ;;
  "repo view") echo '{"isPrivate": true, "defaultBranchRef": {"name": "'"$(cat "$FAKE_GH/default" 2>/dev/null || echo main)"'"}}' ;;
  "pr create")
    [ -f "$FAKE_GH/pr_fails" ] && { echo "pull request create failed: ghp_abcdefghijklmnopqrstuvwxyz0123456789" >&2; exit 1; }
    echo "https://github.com/$4/pull/7" ;;
  *) exit 2 ;;
esac
"""
STATUS = """github.com
  ✓ Logged in to github.com account other (keyring)
  - Active account: false
  ✓ Logged in to github.com account dana (keyring)
  - Active account: true
"""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def gh(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "gh"
    (home / "bin").mkdir(parents=True)
    (home / "hub").mkdir()
    script = home / "bin" / "gh"
    script.write_text(FAKE_GH)
    script.chmod(0o755)
    (home / "status").write_text(STATUS)
    config = home / "gitconfig"
    config.write_text(
        f'[user]\n name = Dana\n email = dana@example.com\n[init]\n defaultBranch = main\n[url "file://{home}/hub/"]\n insteadOf = https://github.com/\n'
    )
    monkeypatch.setenv("FAKE_GH", str(home))
    monkeypatch.setenv("PATH", f"{home / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return home


@pytest.fixture
def project(tmp_path: Path, fake_redis) -> Path:
    """An empty repo with `app/a.py` and `README.md` written from a run."""
    root = tmp_path / "my shop"
    root.mkdir()
    git(root, "init", "-q")
    write_run(fake_redis, root, {"app/a.py": "x = 1", "README.md": "# Shop"})
    return root


def write_run(redis_client, root: Path, files: dict[str, str]) -> None:
    mirror = Mirror(redis_client)
    plan = blueprint([agent("w", parent_id=None)]).model_copy(update={"intent": "Build a small shop"})
    mirror.provision_run(R, "p", plan, "claude-x", None, plan=plan, project_root=str(root.resolve()))
    mirror.write_node(R, "w", status="completed", result="\n".join(block(p, c) for p, c in files.items()))
    mirror.write_run(R, status="completed")
    apply_files(redis_client, R, root, [
        FileChoice(path=f.path, agent_id=f.agent_id, content_hash=f.content_hash, disk_hash=f.disk_hash)
        for f in review_files(redis_client, R, root).files if f.can_apply
    ])


def with_history(root: Path) -> Path:
    """The project already has a commit, pushed to `origin`."""
    (root / "old.txt").write_text("old\n")
    git(root, "add", "old.txt")
    git(root, "commit", "-q", "-m", "first")
    remote = root.parent / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-q", "origin", "main")
    return remote


def ask(redis_client, root: Path, **changes) -> PushRequest:
    preview = preview_push(redis_client, R, root)
    values = {
        "new_repo": preview.suggested_repo, "account": preview.account.login, "message": preview.suggested_message,
        "on_branch": preview.branch, "head": preview.head,
        "files": [PushFileChoice(path=f.path, hash=f.hash) for f in preview.files if f.ticked],
    }
    return PushRequest(**{**values, **changes})


def to_origin(redis_client, root: Path, **changes) -> PushRequest:
    return ask(redis_client, root, **{"new_repo": None, "remote": "origin", "branch": "run/shop", **changes})


def files_in(repo: Path, ref: str = "main") -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()


def calls(gh: Path) -> list[str]:
    return (gh / "calls").read_text().splitlines()


# --- where it goes ----------------------------------------------------------


def test_the_preview_shows_everything_and_changes_nothing(fake_redis, project, gh) -> None:
    preview = preview_push(fake_redis, R, project)
    assert preview.problem is None and preview.last is None
    assert (preview.branch, preview.has_commits, preview.remotes) == ("main", False, [])
    assert (preview.account.login, preview.account.other_accounts) == ("dana", 1)
    assert (preview.suggested_repo, preview.suggested_branch) == ("my-shop", "run/build-a-small-shop")
    assert "Build a small shop" in preview.suggested_message
    assert [(f.path, f.ticked, f.secrets) for f in preview.files] == [("app/a.py", True, []), ("README.md", True, [])]
    assert not any("create" in call for call in calls(gh)) and git(project, "status", "--porcelain") == "?? README.md\n?? app/"


def test_a_new_private_repo_gets_exactly_the_files(fake_redis, project, gh) -> None:
    (project / "notes.txt").write_text("mine")
    done = push_run(fake_redis, R, project, ask(fake_redis, project)).last
    hub = gh / "hub/dana/my-shop.git"
    assert files_in(hub) == ["README.md", "app/a.py"]
    assert not preview_push(fake_redis, R, project).running
    assert done.done and done.error is None and done.repo_url == "https://github.com/dana/my-shop"
    assert done.steps == ["create", "connect", "commit", "push"]
    assert "repo create dana/my-shop --private" in calls(gh)
    assert git(project, "log", "--format=%s|%an") == "Add files from an AI Agent Wrapper run|Dana"
    assert git(project, "status", "--porcelain") == "?? notes.txt"
    after = preview_push(fake_redis, R, project)
    assert [f.notes for f in after.files] == [["Already committed."]] * 2 and not any(f.can_push for f in after.files)


def test_an_existing_remote_gets_a_new_branch(fake_redis, project) -> None:
    remote = with_history(project)
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project)).last
    assert files_in(remote, "run/shop") == ["README.md", "app/a.py", "old.txt"] and files_in(remote) == ["old.txt"]
    assert done.steps == ["branch", "commit", "push"] and (done.branch, done.base) == ("run/shop", "main")
    assert git(project, "branch", "--show-current") == "run/shop"


def test_other_changes_stay_as_they_were(fake_redis, project) -> None:
    with_history(project)
    (project / "staged.txt").write_text("s")
    git(project, "add", "staged.txt")
    (project / "old.txt").write_text("edited")
    push_run(fake_redis, R, project, to_origin(fake_redis, project))
    assert git(project, "show", "--name-only", "--format=").splitlines() == ["README.md", "app/a.py"]
    assert git(project, "diff", "--cached", "--name-only") == "staged.txt"
    assert git(project, "diff", "--name-only") == "old.txt"


@pytest.mark.parametrize("folder", ["", "shop"])
def test_a_committed_file_the_run_changed(fake_redis, tmp_path, folder) -> None:
    top = tmp_path / "repo"
    root = top / folder
    root.mkdir(parents=True)
    git(top, "init", "-q")
    (root / "a.py").write_text("old\n")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "start")
    remote = with_history(top)
    write_run(fake_redis, root, {"a.py": "new"})
    (file,) = preview_push(fake_redis, R, root).files
    assert file.can_push and file.ticked and file.notes == []
    push_run(fake_redis, R, root, to_origin(fake_redis, root))
    name = f"{folder}/a.py" if folder else "a.py"
    assert git(remote, "show", f"run/shop:{name}") == "new" and git(remote, "show", f"main:{name}") == "old"


def test_a_public_repo_only_when_asked(fake_redis, project, gh) -> None:
    push_run(fake_redis, R, project, ask(fake_redis, project, private=False))
    assert "repo create dana/my-shop --public" in calls(gh)


def test_ghs_ssh_setting_is_followed(gh) -> None:
    assert module.github_cli.clone_url("a/b") == "https://github.com/a/b.git"
    (gh / "protocol").write_text("ssh")
    assert module.github_cli.clone_url("a/b") == "git@github.com:a/b.git"


def test_the_push_itself_uses_ghs_sign_in(fake_redis, project, monkeypatch) -> None:
    with_history(project)
    seen, real = [], module.run_git
    monkeypatch.setattr(module, "_sign_in", lambda *_a: ["-c", "test.signin=1"])
    monkeypatch.setattr(module, "run_git", lambda root, *args, **kw: (seen.append(args), real(root, *args, **kw))[1])
    push_run(fake_redis, R, project, to_origin(fake_redis, project))
    network = [args for args in seen if "push" in args or "ls-remote" in args]
    assert len(network) == 2 and all(args[:2] == ("-c", "test.signin=1") for args in network)


# --- gh ---------------------------------------------------------------------


@pytest.mark.parametrize("state", ["missing", "signed_out"])
def test_without_gh_existing_remotes_still_work(fake_redis, project, gh, monkeypatch, state) -> None:
    remote = with_history(project)
    if state == "missing":
        (gh / "bin/gh").unlink()
        monkeypatch.setattr(module.github_cli.shutil, "which", lambda _name: None)
    else:
        (gh / "signed_out").touch()
    preview = preview_push(fake_redis, R, project)
    assert preview.account.login is None and "gh auth login" in preview.account.problem and preview.problem is None
    with pytest.raises(PushRefusedError, match="gh auth login"):
        push_run(fake_redis, R, project, ask(fake_redis, project, branch="x"))
    push_run(fake_redis, R, project, to_origin(fake_redis, project))
    assert "app/a.py" in files_in(remote, "run/shop")


def test_a_taken_name_commits_nothing_and_can_be_changed(fake_redis, project, gh) -> None:
    (gh / "hub/dana/my-shop.git").mkdir(parents=True)
    with pytest.raises(PushFailedError, match="already exists"):
        push_run(fake_redis, R, project, ask(fake_redis, project))
    last = preview_push(fake_redis, R, project).last
    assert last.steps == [] and "already exists" in last.error and git(project, "remote") == ""
    assert push_run(fake_redis, R, project, ask(fake_redis, project, new_repo="shop-2")).last.done


def test_a_switched_account_is_refused(fake_redis, project, gh) -> None:
    request = ask(fake_redis, project)
    (gh / "status").write_text(STATUS.replace("false", "x").replace("true", "false").replace("x", "true"))
    with pytest.raises(PushRefusedError, match="now other"):
        push_run(fake_redis, R, project, request)
    assert not any("repo create" in call for call in calls(gh))


# --- failures and retries ---------------------------------------------------


def test_a_fixed_repo_name_never_goes_to_the_one_made_before(fake_redis, project, gh, monkeypatch) -> None:
    real = module._run

    def fail(root, *args, **kw):
        if args[0] == "remote":
            raise module.GitError("disk trouble")
        return real(root, *args, **kw)

    monkeypatch.setattr(module, "_run", fail)
    with pytest.raises(PushFailedError, match="dana/my-shop was created on GitHub"):
        push_run(fake_redis, R, project, ask(fake_redis, project))
    monkeypatch.setattr(module, "_run", real)
    with pytest.raises(PushRefusedError, match="already created as private"):
        push_run(fake_redis, R, project, ask(fake_redis, project, private=False))
    done = push_run(fake_redis, R, project, ask(fake_redis, project, new_repo="shop-2")).last
    assert done.repo_url == "https://github.com/dana/shop-2"
    assert files_in(gh / "hub/dana/shop-2.git") and git(gh / "hub/dana/my-shop.git", "branch") == ""


def test_a_new_repo_for_a_project_with_commits_gets_its_main_branch_too(fake_redis, project, gh) -> None:
    (project / "old.txt").write_text("old\n")
    git(project, "add", "old.txt")
    git(project, "commit", "-q", "-m", "first")
    push_run(fake_redis, R, project, ask(fake_redis, project, branch="run/shop"))
    hub = gh / "hub/dana/my-shop.git"
    assert files_in(hub) == ["old.txt"] and files_in(hub, "run/shop") == ["README.md", "app/a.py", "old.txt"]


def _rejected(redis_client, project: Path) -> Path:
    """A push that committed and was then refused by the remote."""
    remote = with_history(project)
    hook = _hook(remote, "pre-receive", "exit 1")
    with pytest.raises(PushFailedError):
        push_run(redis_client, R, project, to_origin(redis_client, project))
    hook.unlink()
    return remote


def test_retry_pushes_only_the_commit_that_was_confirmed(fake_redis, project) -> None:
    remote = _rejected(fake_redis, project)
    git(project, "commit", "-q", "--allow-empty", "-m", "private notes")
    with pytest.raises(PushRefusedError, match="has changed since"):
        push_run(fake_redis, R, project, PushRequest(resume=True))
    assert git(remote, "branch", "--list", "run/*") == ""


def test_retry_refuses_a_remote_that_moved(fake_redis, project, tmp_path) -> None:
    _rejected(fake_redis, project)
    git(project, "remote", "set-url", "origin", str(tmp_path / "elsewhere.git"))
    with pytest.raises(PushRefusedError, match="same place"):
        push_run(fake_redis, R, project, PushRequest(resume=True))


def test_an_unfinished_push_can_be_stopped(fake_redis, project) -> None:
    _rejected(fake_redis, project)
    with pytest.raises(PushRefusedError, match="isn't finished"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project, branch="run/b"))
    last = push_run(fake_redis, R, project, PushRequest(drop=True)).last
    assert last.dropped and last.commit
    with pytest.raises(PushRefusedError, match="no unfinished push"):
        push_run(fake_redis, R, project, PushRequest(resume=True))
    (project / "README.md").write_text("more")
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project, branch="run/b")).last
    assert done.done


def test_a_second_push_suggests_a_free_branch_and_keeps_the_first(fake_redis, project) -> None:
    with_history(project)
    first = preview_push(fake_redis, R, project).suggested_branch
    push_run(fake_redis, R, project, to_origin(fake_redis, project, branch=first))
    (project / "README.md").write_text("more")
    preview = preview_push(fake_redis, R, project)
    assert preview.suggested_branch == f"{first}-2"
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project, branch=preview.suggested_branch)).last
    assert [e.branch for e in done.earlier] == [first]


@pytest.mark.parametrize("body", ["echo '# tidy' >> README.md; git add README.md", "echo x > extra.txt; git add extra.txt"])
def test_a_hook_that_changes_the_commit_stops_the_push_until_you_look(fake_redis, project, body) -> None:
    remote = with_history(project)
    _hook(project / ".git", "pre-commit", body)
    with pytest.raises(PushFailedError, match="git hook changed"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    assert git(remote, "branch", "--list", "run/*") == ""
    assert push_run(fake_redis, R, project, PushRequest(resume=True)).last.done


def test_a_commit_whose_record_was_lost_is_found_again(fake_redis, project, monkeypatch) -> None:
    remote = with_history(project)
    real = module._Push.did

    def lost(self, step):
        if step == "commit":
            raise StoreUnavailableError("gone")
        real(self, step)

    monkeypatch.setattr(module._Push, "did", lost)
    with pytest.raises(StoreUnavailableError):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    monkeypatch.setattr(module._Push, "did", real)
    record = Mirror(fake_redis).read_push(R)
    Mirror(fake_redis).write_push(R, record.model_copy(update={"commit": None}))
    assert preview_push(fake_redis, R, project).last.steps == ["branch", "commit"]
    assert push_run(fake_redis, R, project, PushRequest(resume=True)).last.done
    assert "app/a.py" in files_in(remote, "run/shop")


def test_a_slow_hook_is_stopped_and_leaves_no_lock(fake_redis, project, monkeypatch) -> None:
    with_history(project)
    before = git(project, "status", "--porcelain")
    monkeypatch.setattr(module, "COMMIT_TIMEOUT", 1)
    hook = _hook(project / ".git", "pre-commit", "sleep 30")
    with pytest.raises(PushFailedError, match="git commit took longer"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    assert not list((project / ".git").glob("*.lock")) and git(project, "status", "--porcelain") == before
    hook.unlink()
    monkeypatch.undo()


def _hook(where: Path, name: str, body: str) -> Path:
    hook = where / "hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\n")
    hook.chmod(0o755)
    return hook


def test_a_rejected_push_keeps_the_commit_and_retry_only_pushes(fake_redis, project) -> None:
    remote = with_history(project)
    hook = _hook(remote, "pre-receive", "echo not allowed; exit 1")
    with pytest.raises(PushFailedError, match="not allowed"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    last = preview_push(fake_redis, R, project).last
    assert last.steps == ["branch", "commit"] and last.commit and not last.done
    hook.unlink()
    done = push_run(fake_redis, R, project, PushRequest(resume=True)).last
    assert done.done and done.error is None and done.commit == last.commit
    assert git(remote, "rev-list", "--count", "run/shop") == "2"
    with pytest.raises(PushRefusedError, match="no unfinished push"):
        push_run(fake_redis, R, project, PushRequest(resume=True))


def test_a_failing_hook_commits_nothing_and_the_branch_is_used_again(fake_redis, project) -> None:
    remote = with_history(project)
    (project / "staged.txt").write_text("s")
    git(project, "add", "staged.txt")
    before = git(project, "status", "--porcelain")
    hook = _hook(project / ".git", "pre-commit", "echo lint failed; exit 1")
    with pytest.raises(PushFailedError, match="lint failed"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    assert git(project, "status", "--porcelain") == before and git(project, "rev-list", "--count", "HEAD") == "1"
    assert git(remote, "branch", "--list", "run/*") == ""
    hook.unlink()
    assert preview_push(fake_redis, R, project).made_branch == "run/shop"
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project, branch=None)).last
    assert done.done and done.steps == ["branch", "commit", "push"] and done.base == "main"


def test_a_failed_first_commit_reuses_the_created_repo(fake_redis, project, gh) -> None:
    hook = _hook(project / ".git", "pre-commit", "exit 1")
    with pytest.raises(PushFailedError):
        push_run(fake_redis, R, project, ask(fake_redis, project))
    assert git(project, "status", "--porcelain") == "?? README.md\n?? app/"
    hook.unlink()
    done = push_run(fake_redis, R, project, ask(fake_redis, project, new_repo=None, remote="origin")).last
    assert done.steps == ["create", "connect", "commit", "push"]
    assert len([c for c in calls(gh) if c.startswith("repo create")]) == 1
    assert files_in(gh / "hub/dana/my-shop.git") == ["README.md", "app/a.py"]


def test_a_repo_created_but_not_connected_isnt_created_twice(fake_redis, project, gh, monkeypatch) -> None:
    real = module._run

    def fail(root, *args, **kw):
        if args[0] == "remote":
            raise module.GitError("disk trouble")
        return real(root, *args, **kw)

    monkeypatch.setattr(module, "_run", fail)
    with pytest.raises(PushFailedError, match="disk trouble"):
        push_run(fake_redis, R, project, ask(fake_redis, project))
    monkeypatch.setattr(module, "_run", real)
    done = push_run(fake_redis, R, project, ask(fake_redis, project)).last
    assert done.done and len([c for c in calls(gh) if c.startswith("repo create")]) == 1


# --- refusals ---------------------------------------------------------------


def test_the_run_itself_must_have_ended(fake_redis, project) -> None:
    request = ask(fake_redis, project)
    Mirror(fake_redis).write_run(R, status="executing")
    assert "hasn't ended" in preview_push(fake_redis, R, project).problem
    with pytest.raises(PushRefusedError, match="hasn't ended"):
        push_run(fake_redis, R, project, request)


def test_a_branch_switched_after_it_was_shown(fake_redis, project) -> None:
    with_history(project)
    request = to_origin(fake_redis, project)
    git(project, "switch", "-q", "-c", "secret-work")
    with pytest.raises(PushRefusedError, match="changed since you looked"):
        push_run(fake_redis, R, project, request)


def test_a_secret_in_the_message(fake_redis, project) -> None:
    with pytest.raises(PushRefusedError, match="commit message may contain a secret"):
        push_run(fake_redis, R, project, ask(fake_redis, project, message="use ghp_" + "a1B2" * 9))


def test_a_remote_with_several_or_other_push_addresses(fake_redis, project, tmp_path) -> None:
    with_history(project)
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True)
    git(project, "push", "-q", str(other), "main:run/shop")
    git(project, "remote", "set-url", "--push", "origin", str(other))
    # Checked where it would go, not where a fetch reads.
    with pytest.raises(PushRefusedError, match="already has a branch"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    git(project, "remote", "set-url", "--add", "--push", "origin", str(tmp_path / "origin.git"))
    with pytest.raises(PushRefusedError, match="several addresses"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))


def test_branch_names_that_nest(fake_redis, project) -> None:
    with_history(project)
    git(project, "branch", "run")
    with pytest.raises(PushRefusedError, match="branch named run"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))


def test_a_file_that_is_gone_is_said_so(fake_redis, project) -> None:
    (project / "README.md").unlink()
    gone = preview_push(fake_redis, R, project).files[1]
    assert (gone.path, gone.can_push) == ("README.md", False) and "any more" in gone.notes[0]


def test_a_project_in_a_folder_of_a_repo(fake_redis, tmp_path) -> None:
    top = tmp_path / "mono"
    (top / "shop").mkdir(parents=True)
    git(top, "init", "-q")
    write_run(fake_redis, top / "shop", {"a.py": "x"})
    remote = with_history(top)
    done = push_run(fake_redis, R, top / "shop", to_origin(fake_redis, top / "shop")).last
    assert done.done and files_in(remote, "run/shop") == ["old.txt", "shop/a.py"]


def test_no_identity(fake_redis, project, gh) -> None:
    request = ask(fake_redis, project)
    (gh / "gitconfig").write_text("")
    assert "user.name" in preview_push(fake_redis, R, project).problem
    with pytest.raises(PushRefusedError, match="user.name"):
        push_run(fake_redis, R, project, request)


def test_a_secret_blocks_until_push_anyway(fake_redis, project, gh) -> None:
    token = "ghp_" + "a1B2" * 9
    (project / "app/a.py").write_text(f"T = '{token}'\n")
    preview = preview_push(fake_redis, R, project)
    assert preview.files[0].secrets == ["GitHub token"] and "Changed since" in preview.files[0].notes[0]
    with pytest.raises(PushRefusedError) as raised:
        push_run(fake_redis, R, project, ask(fake_redis, project))
    assert "app/a.py" in str(raised.value) and token not in str(raised.value)
    assert not any("repo create" in call for call in calls(gh))
    chosen = [PushFileChoice(path=f.path, hash=f.hash, push_anyway=bool(f.secrets)) for f in preview.files]
    assert push_run(fake_redis, R, project, ask(fake_redis, project, files=chosen)).last.done


def test_a_file_changed_after_it_was_shown(fake_redis, project, gh, monkeypatch) -> None:
    request = ask(fake_redis, project)
    (project / "README.md").write_text("edited")
    with pytest.raises(FilesChangedError):
        push_run(fake_redis, R, project, request)
    assert preview_push(fake_redis, R, project).last is None
    # And between the first steps and the commit.
    request = ask(fake_redis, project)
    real = module.github_cli.create_repo

    def slow(slug, *, private):
        real(slug, private=private)
        (project / "README.md").write_text("edited again")

    monkeypatch.setattr(module.github_cli, "create_repo", slow)
    with pytest.raises(PushFailedError, match="README.md changed while pushing"):
        push_run(fake_redis, R, project, request)
    assert not module._has_commits(project)


def test_ignored_files_cant_be_pushed(fake_redis, project) -> None:
    (project / ".gitignore").write_text("app/\n")
    preview = preview_push(fake_redis, R, project)
    assert [(f.path, f.can_push) for f in preview.files] == [("app/a.py", False), ("README.md", True)]
    assert "ignores" in preview.files[0].notes[0]
    with pytest.raises(PushRefusedError, match="ignores"):
        push_run(fake_redis, R, project, ask(fake_redis, project, files=[PushFileChoice(path="app/a.py", hash=preview.files[0].hash)]))


def test_names_that_often_hold_secrets(fake_redis, tmp_path) -> None:
    root = tmp_path / "env"
    root.mkdir()
    git(root, "init", "-q")
    write_run(fake_redis, root, {".env": "A=1"})
    assert preview_push(fake_redis, R, root).files[0].secrets == ["file name that often holds secrets"]
    with pytest.raises(PushRefusedError, match="Push anyway"):
        push_run(fake_redis, R, root, ask(fake_redis, root))


def test_secrets_in_the_task_or_a_hooks_output_arent_repeated(fake_redis, project) -> None:
    token = "ghp_" + "a1B2" * 9
    Mirror(fake_redis).write_run(R, intent=f"Use {token} to build")
    preview = preview_push(fake_redis, R, project)
    assert token not in preview.suggested_message and "a1b2a1b2" not in preview.suggested_branch
    _hook(project / ".git", "pre-commit", f"echo {token} https://user:sekrit@example.com; exit 1")
    with pytest.raises(PushFailedError) as raised:
        push_run(fake_redis, R, project, ask(fake_redis, project))
    shown = f"{raised.value} {preview_push(fake_redis, R, project).last.error}"
    assert token not in shown and "sekrit" not in shown and "example.com" in shown


@pytest.mark.parametrize("name", ["rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG"])
def test_anything_under_way_is_refused(fake_redis, project, name) -> None:
    with_history(project)
    (project / ".git" / name).mkdir()
    assert "under way" in preview_push(fake_redis, R, project).problem


def test_detached_head_and_a_merge_under_way(fake_redis, project) -> None:
    with_history(project)
    request = to_origin(fake_redis, project)
    (project / ".git/MERGE_HEAD").write_text(git(project, "rev-parse", "HEAD"))
    with pytest.raises(PushRefusedError, match="under way"):
        push_run(fake_redis, R, project, request)
    (project / ".git/MERGE_HEAD").unlink()
    git(project, "switch", "-q", "--detach")
    with pytest.raises(PushRefusedError, match="isn't on a branch"):
        push_run(fake_redis, R, project, request)


def test_another_run_executing_here(fake_redis, project) -> None:
    mirror, plan = Mirror(fake_redis), blueprint([agent("x", parent_id=None)])
    mirror.provision_run("b" * 32, "q", plan, "m", None, plan=plan, project_root=str(project.resolve()))
    mirror.write_run("b" * 32, status="executing")
    for request in (ask(fake_redis, project), PushRequest(init=True)):
        with pytest.raises(PushRefusedError, match="Another run"):
            push_run(fake_redis, R, project, request)


def test_branches_and_remotes_that_wont_do(fake_redis, project, tmp_path) -> None:
    request = to_origin(fake_redis, project)
    with pytest.raises(PushRefusedError, match="any more"):
        push_run(fake_redis, R, project, request)
    remote = with_history(project)
    for name, why in (("main", "already exists"), ("a b", "valid"), ("-x", "valid"), ("", "valid")):
        with pytest.raises(PushRefusedError, match=why):
            push_run(fake_redis, R, project, to_origin(fake_redis, project, branch=name))
    git(remote, "branch", "run/shop", "main")
    with pytest.raises(PushRefusedError, match="already has a branch"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project))
    with pytest.raises(PushRefusedError, match="remote on GitHub"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project, branch="run/b", pull_request=True))
    assert git(project, "branch", "--show-current") == "main"


def test_a_remote_with_commits_and_a_project_without(fake_redis, project, tmp_path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    git(project, "remote", "add", "origin", str(with_history(other)))
    with pytest.raises(PushRefusedError, match="can't be joined"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project, branch=None))


def test_not_a_repo(fake_redis, tmp_path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    write_run(fake_redis, root, {"a.py": "x"})
    preview = preview_push(fake_redis, R, root)
    assert preview.not_a_repo and preview.files == []
    with pytest.raises(PushRefusedError, match="isn't a git repo"):
        push_run(fake_redis, R, root, PushRequest(new_repo="x", message="m"))
    after = push_run(fake_redis, R, root, PushRequest(init=True))
    assert not after.not_a_repo and not after.running and after.problem is None and [f.path for f in after.files] == ["a.py"]
    with pytest.raises(PushRefusedError, match="already in the git repo"):
        push_run(fake_redis, R, root, PushRequest(init=True))


def test_one_push_at_a_time(fake_redis, project) -> None:
    request = ask(fake_redis, project)
    with module._push_lock:
        with pytest.raises(PushRefusedError, match="already running"):
            push_run(fake_redis, R, project, request)


def test_a_reload_during_a_push_shows_it_running(fake_redis, project, monkeypatch) -> None:
    seen = []
    real = module.github_cli.create_repo

    def watched(slug, *, private):
        seen.append(preview_push(fake_redis, R, project).running)
        real(slug, private=private)

    monkeypatch.setattr(module.github_cli, "create_repo", watched)
    assert not push_run(fake_redis, R, project, ask(fake_redis, project)).running and seen == [True]


def test_the_saved_report_is_offered_unticked(fake_redis, project) -> None:
    save_run(fake_redis, R, project)
    report = [f for f in preview_push(fake_redis, R, project).files if f.kind == "report"]
    assert {Path(f.path).name for f in report} == {"run.md", "run.json", "w.md"} and not any(f.ticked for f in report)


def test_credentials_never_show(fake_redis, project) -> None:
    git(project, "remote", "add", "origin", "https://user:sekrit@example.invalid/x.git")
    assert preview_push(fake_redis, R, project).remotes[0].url == "https://example.invalid/x.git"


# --- pull requests (addresses on GitHub, answers from the fake) --------------


@pytest.fixture
def on_github(project, monkeypatch) -> Path:
    remote = with_history(project)
    real = module._remotes
    monkeypatch.setattr(module, "_remotes", lambda root: [r.model_copy(update={"github": "dana/shop"}) for r in real(root)])
    return remote


def test_a_pull_request_is_opened_against_the_branch_it_came_from(fake_redis, project, gh, on_github) -> None:
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project, pull_request=True)).last
    assert done.pull_request_url == "https://github.com/dana/shop/pull/7" and done.steps[-1] == "pull_request"
    (call,) = [c for c in calls(gh) if c.startswith("pr create")]
    assert "--repo dana/shop --head run/shop --title Add files from an AI Agent Wrapper run" in call
    assert "--base main" in (gh / "calls").read_text()
    assert preview_push(fake_redis, R, project).remotes[0].private is True


def test_a_pull_request_needs_something_to_go_into(fake_redis, project, gh, on_github) -> None:
    (gh / "default").write_text("gone")
    git(project, "switch", "-q", "-c", "local-only")
    with pytest.raises(PushRefusedError, match="local-only isn't on origin"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project, pull_request=True))
    git(on_github, "update-ref", "-d", "refs/heads/main")
    with pytest.raises(PushRefusedError, match="empty"):
        push_run(fake_redis, R, project, to_origin(fake_redis, project, pull_request=True))


def test_a_pull_request_goes_into_the_repos_main_branch(fake_redis, project, gh, on_github) -> None:
    git(on_github, "branch", "trunk", "main")
    (gh / "default").write_text("trunk")
    git(project, "switch", "-q", "-c", "run/earlier")
    assert preview_push(fake_redis, R, project).remotes[0].default_branch == "trunk"
    done = push_run(fake_redis, R, project, to_origin(fake_redis, project, pull_request=True)).last
    assert (done.base, done.pull_request_into) == ("run/earlier", "trunk") and "--base trunk" in (gh / "calls").read_text()


def test_a_failed_pull_request_is_retried_alone_and_hides_tokens(fake_redis, project, gh, on_github) -> None:
    (gh / "pr_fails").touch()
    with pytest.raises(PushFailedError) as raised:
        push_run(fake_redis, R, project, to_origin(fake_redis, project, pull_request=True))
    assert "ghp_" not in str(raised.value) and "[hidden]" in str(raised.value)
    (gh / "pr_fails").unlink()
    done = push_run(fake_redis, R, project, PushRequest(resume=True)).last
    assert done.done and done.steps == ["branch", "commit", "push", "pull_request"]


def test_an_existing_pull_request_is_taken_as_the_one_asked_for(gh) -> None:
    script = (gh / "bin/gh").read_text().replace(
        'echo "https://github.com/$4/pull/7" ;;',
        "echo 'a pull request for branch \"x\" already exists:\nhttps://github.com/dana/shop/pull/3' >&2; exit 1 ;;",
    )
    (gh / "bin/gh").write_text(script)
    url = module.github_cli.create_pull_request("dana/shop", head="x", base="main", title="t" * 400, body="")
    assert url == "https://github.com/dana/shop/pull/3" and "t" * 251 not in (gh / "calls").read_text()


def test_github_pushes_use_ghs_sign_in_only_when_there_is_one(project, gh, monkeypatch) -> None:
    monkeypatch.setattr(module, "_line", lambda *_a: "https://github.com/dana/shop.git")
    assert "credential.helper=!gh auth git-credential" in module._sign_in(project, "origin")
    (gh / "signed_out").touch()
    assert module._sign_in(project, "origin") == []
    (gh / "signed_out").unlink()
    monkeypatch.setattr(module, "_line", lambda *_a: "https://gitlab.com/dana/shop.git")
    assert module._sign_in(project, "origin") == []


@pytest.mark.parametrize(
    "url", ["https://github.com/a/b.git", "https://github.com/a/b", "git@github.com:a/b.git", "ssh://git@github.com/a/b.git"]
)
def test_github_addresses(project, url) -> None:
    git(project, "remote", "add", "x", url)
    if not url.startswith("https"):  # the tests redirect https
        assert module._remotes(project)[0].github == "a/b"
    assert module._GITHUB.fullmatch(module.scrub(url)).group(1) == "a/b"


# --- endpoints --------------------------------------------------------------


def test_the_endpoints(fake_redis, project, gh) -> None:
    api = TestClient(app, base_url="http://localhost:8000")
    body = json.loads(ask(fake_redis, project).model_dump_json())
    kind = {"content-type": "application/json"}
    for headers, status in (({"content-type": "text/plain"}, 415), ({**kind, "origin": "https://evil.example"}, 403), ({**kind, "host": "evil.example"}, 403)):
        assert api.post(f"/api/runs/{R}/push", content=json.dumps(body), headers=headers).status_code == status
    assert api.get(f"/api/runs/{R}/push", headers={"host": "evil.example"}).status_code == 403
    refused = api.post(f"/api/runs/{R}/push", json={**body, "message": " "})
    assert (refused.status_code, refused.json()["error_code"]) == (400, "push.refused")
    (gh / "hub/dana/taken.git").mkdir(parents=True)
    failed = api.post(f"/api/runs/{R}/push", json={**body, "new_repo": "taken"})
    assert (failed.status_code, failed.json()["error_code"]) == (502, "push.failed")
    assert api.post(f"/api/runs/{R}/push", json=body).json()["last"]["done"] is True


def test_push_to_same_branch_updates_existing_pr(fake_redis, project, gh, on_github, monkeypatch) -> None:
    # Start on an existing feature/PR branch that is already on origin.
    git(project, "switch", "-q", "-c", "run/feature-fix")
    git(project, "push", "-q", "--set-upstream", "origin", "run/feature-fix")

    monkeypatch.setattr(
        module.github_cli,
        "open_pull_request",
        lambda slug, branch: (17, f"https://github.com/{slug}/pull/17", "Add portfolio project")
        if branch == "run/feature-fix"
        else None,
    )

    preview = preview_push(fake_redis, R, project)
    assert preview.remotes[0].open_pr_number == 17
    assert preview.remotes[0].open_pr_url == "https://github.com/dana/shop/pull/17"
    assert preview.remotes[0].open_pr_title == "Add portfolio project"

    req = to_origin(fake_redis, project, branch=None, same_branch=True, pull_request=False)
    done = push_run(fake_redis, R, project, req).last
    assert done.done is True
    assert done.branch == "run/feature-fix"
    assert done.steps == ["commit", "push"]
    assert done.pull_request_url == "https://github.com/dana/shop/pull/17"
    # Stayed on the same branch and pushed the new commit to origin.
    assert git(project, "symbolic-ref", "--short", "HEAD") == "run/feature-fix"
    assert git(on_github, "rev-parse", "refs/heads/run/feature-fix") == done.commit
    assert not [c for c in calls(gh) if c.startswith("pr create")]


def test_push_to_same_branch_refuses_default_branch(fake_redis, project, gh, on_github) -> None:
    # Currently on main (the repo's default branch): must refuse same_branch=True.
    req = to_origin(fake_redis, project, branch=None, same_branch=True, pull_request=False)
    with pytest.raises(PushRefusedError, match="default branch main"):
        push_run(fake_redis, R, project, req)

