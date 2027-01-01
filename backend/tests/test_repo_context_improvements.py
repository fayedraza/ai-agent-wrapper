"""Tests for repo context visibility, agent file tree, and orphan top-level
folder warnings (preventing parallel directory hallucinations like PRs #14/#15)."""

from __future__ import annotations

from pathlib import Path

from brain.meta_planner.decompose import _read_project_context
from brain.meta_planner.models import AgentSpec, Node
from engine.agent_call import build_user_message
from engine.apply_files import review_files
from engine.mirror import Mirror


def test_planner_context_includes_full_tree_and_prioritizes_manifests_and_source(tmp_path: Path) -> None:
    # Create lots of bulky content/*.md files that sort alphabetically BEFORE
    # pyproject.toml, schema/, sync/, and tests/ and would overflow 60k chars.
    content_dir = tmp_path / "content"
    content_dir.mkdir()
    for i in range(25):
        (content_dir / f"post_{i:02d}.md").write_text("Lorem ipsum " * 350, encoding="utf-8")

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "portfolio-sync"\n', encoding="utf-8")
    (tmp_path / "schema").mkdir()
    (tmp_path / "schema" / "content.schema.json").write_text('{"type": "object"}', encoding="utf-8")
    (tmp_path / "sync" / "portfolio_sync").mkdir(parents=True)
    (tmp_path / "sync" / "portfolio_sync" / "syncer.py").write_text("def sync_all():\n    return True\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sync.py").write_text("def test_sync():\n    assert True\n", encoding="utf-8")
    # Secrets and binaries must never appear.
    (tmp_path / ".env").write_text("SECRET=should-not-appear\n", encoding="utf-8")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")

    snapshot = _read_project_context(tmp_path)

    assert "## Project file tree" in snapshot
    assert "- pyproject.toml" in snapshot
    assert "- sync/portfolio_sync/syncer.py" in snapshot
    assert "- schema/content.schema.json" in snapshot
    assert "- tests/test_sync.py" in snapshot
    # Prioritized file contents must actually be included despite bulky content/*.md!
    assert '### pyproject.toml\n[project]\nname = "portfolio-sync"' in snapshot
    assert "### sync/portfolio_sync/syncer.py\ndef sync_all():" in snapshot
    assert "### schema/content.schema.json" in snapshot
    # Secrets never leak.
    assert ".env" not in snapshot
    assert "should-not-appear" not in snapshot


def test_agent_user_message_includes_read_only_file_tree_without_unapproved_contents(tmp_path: Path) -> None:
    (tmp_path / "sync" / "portfolio_sync").mkdir(parents=True)
    (tmp_path / "sync" / "portfolio_sync" / "syncer.py").write_text("UNAPPROVED_SECRET_LOGIC = 1\n", encoding="utf-8")
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "about.md").write_text("Approved about page\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

    spec = AgentSpec(
        node_id="builder",
        parent_id=None,
        task_type="build",
        responsibility="Add research tab",
        depends_on=[],
        nodes=[Node(node_id="n1", topic="about", source="codebase_file", source_ref="content/about.md", required=True)],
    )
    msg = build_user_message("Add research tab", spec, {}, tmp_path)

    assert "Project file tree" in msg
    assert "- sync/portfolio_sync/syncer.py" in msg
    assert "- content/about.md" in msg
    assert "Approved about page" in msg
    # Unapproved file contents and secrets must NOT be exposed.
    assert "UNAPPROVED_SECRET_LOGIC" not in msg
    assert ".env" not in msg


def test_review_files_flags_new_top_level_dirs_in_existing_repo_only(fake_redis, tmp_path: Path) -> None:
    from brain.meta_planner.models import DagBlueprint

    # Existing repo layout with sync/ and content/.
    (tmp_path / "sync" / "portfolio_sync").mkdir(parents=True)
    (tmp_path / "sync" / "portfolio_sync" / "config.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "content").mkdir()

    mirror = Mirror(fake_redis)
    run_id = "a" * 32
    plan = DagBlueprint(
        intent="Add research papers",
        agents=[AgentSpec(node_id="a1", parent_id=None, task_type="build", responsibility="Build", depends_on=[], nodes=[])],
    )
    mirror.provision_run(run_id, "p1", plan, "gemini-2.5-flash", None, plan=plan, project_root=str(tmp_path.resolve()))
    reply = (
        "@@file: portfolio_sync/mapper.py\n```python\nx = 1\n```\n@@end-file\n\n"
        "@@file: research/paper1.md\n```markdown\n# Paper\n```\n@@end-file\n\n"
        "@@file: sync/portfolio_sync/research.py\n```python\ny = 2\n```\n@@end-file\n\n"
        "@@file: tests/test_research.py\n```python\ndef test_ok(): pass\n```\n@@end-file\n"
    )
    mirror.write_node(run_id, "a1", status="completed", result=reply)
    mirror.write_run(run_id, status="completed")

    review = review_files(fake_redis, run_id, tmp_path)
    assert review.new_top_level_dirs == ["portfolio_sync", "research"]

    # Greenfield (empty) repo: creating src/app.py should NOT trigger the warning.
    empty_repo = tmp_path / "greenfield"
    empty_repo.mkdir()
    run_id_2 = "b" * 32
    plan2 = DagBlueprint(
        intent="New app",
        agents=[AgentSpec(node_id="a1", parent_id=None, task_type="build", responsibility="Build", depends_on=[], nodes=[])],
    )
    mirror.provision_run(run_id_2, "p2", plan2, "gemini-2.5-flash", None, plan=plan2, project_root=str(empty_repo.resolve()))
    mirror.write_node(run_id_2, "a1", status="completed", result="@@file: src/app.py\n```python\nx = 1\n```\n@@end-file\n")
    mirror.write_run(run_id_2, status="completed")

    review_empty = review_files(fake_redis, run_id_2, empty_repo)
    assert review_empty.new_top_level_dirs == []


def test_configured_oauth_mcp_server_offers_connect_in_preflight(client, fake_redis, tmp_path: Path) -> None:
    from brain.meta_planner.decompose import _mcp_servers_section
    from brain.meta_planner.estimate import estimate_plan
    from brain.meta_planner.models import DagBlueprint
    from brain.meta_planner.preflight import build_checklist
    from dynamic_tools import official_list
    from dynamic_tools.models import ConfiguredServer
    from engine.plan_store import save_plan
    from tests.conftest import choose_project

    assert official_list.match_configured("notion") is not None
    assert official_list.match_configured("notion-mcp").service == "notion"
    assert official_list.match_configured("work-wiki", "https://mcp.notion.com/mcp").service == "notion"

    failed_notion = ConfiguredServer(
        name="notion",
        scope="user",
        transport="remote",
        status="failed",
        reason="Couldn't start: the server answered HTTP 401 (check its credentials)",
    )
    # Planner prompt explains that failed remote Notion needs browser sign-in via capabilities.
    section = _mcp_servers_section([failed_notion])
    assert "needs browser sign-in" in section
    assert "'notion'" in section

    # Pre-Flight marks failed remote Notion in other_servers with can_sign_in=True.
    choose_project(tmp_path)
    plan = estimate_plan(
        DagBlueprint(
            intent="Sync research papers to Notion",
            agents=[AgentSpec(node_id="syncer", parent_id=None, task_type="build", responsibility="Sync", depends_on=[], nodes=[])],
        ),
        tmp_path,
        model="gemini-2.5-flash",
    )
    checklist = build_checklist(plan, tmp_path / ".claude", servers=[failed_notion])
    assert len(checklist.other_servers) == 1
    other = checklist.other_servers[0]
    assert other.can_sign_in is True
    assert other.official_service == "notion"
    assert other.official_title == "Notion"
    assert "sign in to Notion" in (other.sign_in_hint or "")

    # Clicking "Connect Notion & add to checklist" attaches Notion's official OAuth server.
    plan_id = save_plan(fake_redis, plan, project_root=tmp_path)
    resp = client.post("/api/preflight/connect-server", json={"plan_id": plan_id, "service": "notion"})
    assert resp.status_code == 200
    connected = resp.json()
    items = connected["agents"][0]["items"]
    assert any(
        item["kind"] == "mcp"
        and item["target"] == "com.notion/mcp"
        and item["needs_sign_in"] is True
        and item["pre_approved"] is True
        for item in items
    )

