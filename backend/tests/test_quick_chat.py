"""Tests for Regular Chat (Quick Chat) and custom-file context in both modes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from brain.claude_model import ResolvedModel
from brain.meta_planner.decompose import _read_project_context, decompose_task, sanitize_custom_files
from brain.meta_planner.models import AgentSpec, Node, PlannerOutput
from engine.quick_chat import apply_chat_files, build_chat_context, review_chat_reply
from gateway.main import app, get_agent_client, get_claude_dir, get_model


class _FakeStream:
    def __init__(self, chunks: list[str], *, input_tokens: int = 120, output_tokens: int = 45):
        self._chunks = chunks
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens

    async def __aenter__(self) -> _FakeStream:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        yield SimpleNamespace(
            type="message_start",
            message=SimpleNamespace(usage=SimpleNamespace(input_tokens=self._input_tokens, output_tokens=0)),
        )
        for text in self._chunks:
            yield SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(type="text_delta", text=text),
            )
        yield SimpleNamespace(
            type="message_delta",
            usage=SimpleNamespace(output_tokens=self._output_tokens),
        )


class _FakeAsyncClient:
    def __init__(self, chunks: list[str], captured: list[dict[str, Any]]):
        self._chunks = chunks
        self._captured = captured
        # Mirrors GeminiAsyncClient / OpenAIAsyncClient: messages is initialized in __aenter__.
        self.messages: Any = None

    async def __aenter__(self) -> _FakeAsyncClient:
        self.messages = self
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.messages = None

    def stream(self, **kwargs: Any) -> _FakeStream:
        self._captured.append(kwargs)
        return _FakeStream(self._chunks)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / ".claude").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("Important project notes.\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def api(project: Path) -> TestClient:
    overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_claude_dir] = lambda: project / ".claude"
    app.dependency_overrides[get_model] = lambda: ResolvedModel("gemini-3.8-flash", "test", provider="gemini")
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides = overrides


def test_sanitize_custom_files_blocks_traversal_and_protected(project: Path) -> None:
    outside = project.parent / "outside.txt"
    outside.write_text("nope", encoding="utf-8")
    result = sanitize_custom_files(
        project,
        [
            "./src/app.py",
            "src/app.py",
            "../outside.txt",
            "/etc/passwd",
            ".git/config",
            ".mcp.json",
            "does/not/exist.py",
            "docs/notes.md",
        ],
    )
    assert result == ["src/app.py", "docs/notes.md"]


def test_read_project_context_prioritizes_custom_files(project: Path) -> None:
    ctx = _read_project_context(project, extra_files=["docs/notes.md"])
    assert "## Developer-selected custom files" in ctx
    assert "Important project notes." in ctx
    # Appears once, not duplicated in the general pass.
    assert ctx.count("### docs/notes.md") == 1


def test_decompose_task_attaches_missing_custom_files_to_root_agent(project: Path) -> None:
    captured: list[dict[str, Any]] = []

    class _FakeSyncClient:
        def __init__(self) -> None:
            self.messages = self

        def parse(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return SimpleNamespace(
                parsed_output=PlannerOutput.model_validate(
                    {
                        "intent": "Update greeting",
                        "agents": [
                            {
                                "node_id": "main-orchestrator",
                                "parent_id": None,
                                "depends_on": [],
                                "task_type": "build",
                                "responsibility": "Update greeting",
                                "nodes": [
                                    {
                                        "node_id": "app-py",
                                        "topic": "App module",
                                        "source": "codebase_file",
                                        "source_ref": "src/app.py",
                                        "neighbors": [],
                                        "required": True,
                                    }
                                ],
                            }
                        ],
                    }
                )
            )

    blueprint = decompose_task(
        "Update greeting",
        project,
        _FakeSyncClient(),  # type: ignore[arg-type]
        extra_files=["src/app.py", "docs/notes.md"],
    )
    assert "Important project notes." in captured[0]["messages"][0]["content"]
    refs = [n.source_ref for n in blueprint.agents[0].nodes if n.source == "codebase_file"]
    assert "src/app.py" in refs
    assert "docs/notes.md" in refs
    assert refs.count("src/app.py") == 1


def test_build_chat_context_respects_auto_and_custom_toggles(project: Path) -> None:
    ctx_off, used_off = build_chat_context(project, include_repo_context=False, custom_files=[])
    assert ctx_off == ""
    assert used_off == []

    ctx_custom, used_custom = build_chat_context(
        project, include_repo_context=False, custom_files=["docs/notes.md"]
    )
    assert "Important project notes." in ctx_custom
    assert "def greet" not in ctx_custom
    assert used_custom == ["docs/notes.md"]


def test_list_project_files_endpoint_excludes_secrets(api: TestClient) -> None:
    res = api.get("/api/projects/files")
    assert res.status_code == 200
    body = res.json()
    assert "src/app.py" in body["files"]
    assert "docs/notes.md" in body["files"]
    assert ".env" not in body["files"]


def test_chat_stream_and_apply_roundtrip(api: TestClient, project: Path) -> None:
    captured: list[dict[str, Any]] = []
    reply = (
        "Updated `src/app.py` to say hello.\n\n"
        "@@why: Change greeting from hi to hello\n"
        "@@file: src/app.py\n"
        "```python\n"
        "def greet():\n"
        "    return 'hello'\n"
        "```\n"
        "@@end-file\n"
    )
    app.dependency_overrides[get_agent_client] = lambda: (lambda: _FakeAsyncClient([reply[:40], reply[40:]], captured))

    res = api.post(
        "/api/chat/stream",
        json={
            "messages": [{"role": "user", "content": "Change greet() to return hello"}],
            "include_repo_context": False,
            "custom_files": ["src/app.py"],
        },
    )
    assert res.status_code == 200
    assert "text/event-stream" in res.headers["content-type"]

    events = [
        json.loads(line[5:].strip())
        for line in res.text.splitlines()
        if line.startswith("data:")
    ]
    assert events[0]["type"] == "meta"
    assert events[0]["custom_files"] == ["src/app.py"]
    assert "def greet():" in captured[0]["system"]

    done = next(e for e in events if e["type"] == "done")
    assert "@@file:" not in done["display_text"]
    assert len(done["files"]) == 1
    proposed = done["files"][0]
    assert proposed["path"] == "src/app.py"
    assert proposed["state"] == "changed"
    assert proposed["can_apply"] is True
    assert proposed["replaced_because"] == "Change greeting from hi to hello"
    assert "-    return 'hi'" in (proposed["diff"] or "")
    assert "+    return 'hello'" in (proposed["diff"] or "")

    # Apply the proposed change.
    apply_res = api.post(
        "/api/chat/apply",
        json={
            "files": [
                {
                    "path": proposed["path"],
                    "content": proposed["content"],
                    "disk_hash": proposed["disk_hash"],
                }
            ]
        },
    )
    assert apply_res.status_code == 200
    assert apply_res.json()["written"] == ["src/app.py"]
    assert "return 'hello'" in (project / "src" / "app.py").read_text(encoding="utf-8")

    # Re-applying with the stale disk_hash must be refused (409).
    stale_res = api.post(
        "/api/chat/apply",
        json={
            "files": [
                {
                    "path": proposed["path"],
                    "content": proposed["content"],
                    "disk_hash": proposed["disk_hash"],
                }
            ]
        },
    )
    assert stale_res.status_code == 409

    # Reviewing again shows the file is now already in the project.
    review_res = api.post("/api/chat/review", json={"reply_text": reply})
    assert review_res.status_code == 200
    assert review_res.json()["files"][0]["state"] == "same"


def test_review_chat_reply_flags_new_top_level_dir_and_blocks_protected_paths(project: Path) -> None:
    reply = (
        "@@file: rogue_pkg/mod.py\n"
        "```python\n"
        "X = 1\n"
        "```\n"
        "@@end-file\n\n"
        "@@file: .git/hooks/pre-commit\n"
        "```sh\n"
        "echo bad\n"
        "```\n"
        "@@end-file\n"
    )
    review = review_chat_reply(reply, project)
    assert review.new_top_level_dirs == ["rogue_pkg"]
    by_path = {f.path: f for f in review.files}
    assert by_path["rogue_pkg/mod.py"].state == "new"
    assert by_path[".git/hooks/pre-commit"].state == "refused"
    assert by_path[".git/hooks/pre-commit"].can_apply is False


def test_chat_push_preview_detects_modified_written_file(api: TestClient, project: Path) -> None:
    import subprocess

    git = ["git", "-C", str(project)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "config", "user.name", "Test"], check=True)
    subprocess.run([*git, "config", "user.email", "t@example.com"], check=True)
    subprocess.run([*git, "add", "src/app.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "initial"], check=True)
    (project / "src" / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")

    res = api.post(
        "/api/chat/push/preview",
        json={"files": ["src/app.py"], "task": "Change greeting to hello"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["branch"] == "main"
    assert body["has_commits"] is True
    assert body["suggested_branch"].startswith("chat/")
    assert len(body["files"]) == 1
    assert body["files"][0]["path"] == "src/app.py"
    assert body["files"][0]["can_push"] is True
    assert body["files"][0]["ticked"] is True

    # Actually push through POST /api/chat/push to a local bare remote.
    bare = project.parent / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    subprocess.run([*git, "remote", "add", "origin", str(bare)], check=True)
    subprocess.run([*git, "push", "-q", "-u", "origin", "main"], check=True)

    preview2 = api.post("/api/chat/push/preview", json={"files": ["src/app.py"], "task": "hello"}).json()
    pushed = api.post(
        "/api/chat/push",
        json={
            "chat_files": ["src/app.py"],
            "task": "hello",
            "new_repo": None,
            "private": True,
            "remote": "origin",
            "account": None,
            "on_branch": preview2["branch"],
            "head": preview2["head"],
            "branch": preview2["suggested_branch"],
            "message": "Update greet to return hello",
            "files": [{"path": "src/app.py", "hash": preview2["files"][0]["hash"], "push_anyway": False}],
            "pull_request": False,
        },
    )
    assert pushed.status_code == 200
    last = pushed.json()["last"]
    assert last["done"] is True
    assert last["error"] is None
    assert last["branch"] == preview2["suggested_branch"]
    assert "push" in last["steps"]


def test_review_chat_reply_captures_mixed_explicit_and_markdown_files(project: Path) -> None:
    reply = (
        "Created all 3 files.\n\n"
        "@@file: docs/one.md\n"
        "```md\n"
        "# One\n"
        "```\n"
        "@@end-file\n\n"
        "### `docs/two.md`\n"
        "```md\n"
        "# Two\n"
        "```\n\n"
        "### `docs/three.md`\n"
        "```md\n"
        "# Three\n"
        "```\n"
    )
    review = review_chat_reply(reply, project)
    paths = [f.path for f in review.files]
    assert paths == ["docs/one.md", "docs/two.md", "docs/three.md"]
    assert all(f.state == "new" and f.can_apply for f in review.files)



