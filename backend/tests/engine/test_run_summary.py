"""Epic 5: what a run's summary needs from the backend, and reading what an
agent wrote before a pause."""

from __future__ import annotations

from fastapi.testclient import TestClient

from engine.apply_files import list_changes, review_files
from engine.mirror import Mirror
from engine.models import EnteredNode
from engine.saved_runs import save_run
from gateway.main import app

from .conftest import agent, blueprint, node
from .test_apply_files import R, _apply, _run
from .test_engine import _run as run_inline
from .test_proposed_files import block


def test_changes_say_what_happened_to_each_file_and_who_did_it(fake_redis, project_root) -> None:
    (project_root / "old.txt").write_text("old\n")
    plan = blueprint([agent("w", parent_id=None), agent("main", depends_on=["w"]), agent("side")])
    mirror = Mirror(fake_redis)
    mirror.provision_run(R, "p", plan, "m", None, plan=plan, project_root=str(project_root.resolve()))
    files = {"w": f"{block('a.py', '1')}\n{block('gone.py', 'x')}", "main": f"{block('a.py', '2')}\n{block('old.txt', 'new')}", "side": "Nothing."}
    for name, text in files.items():
        mirror.write_node(R, name, status="completed", result=text)
    mirror.write_run(R, status="completed")
    assert list_changes(fake_redis, R, project_root).changes == []

    _apply(fake_redis, project_root, *(f for f in review_files(fake_redis, R, project_root).files if f.can_apply and not f.replaced_by))
    (project_root / "gone.py").unlink()
    (project_root / "old.txt").write_text("edited since")

    changes = {c.path: (c.operation, c.now, c.contributors) for c in list_changes(fake_redis, R, project_root).changes}
    assert changes == {
        "a.py": ("created", "unchanged", ["main", "w"]),
        "gone.py": ("created", "missing", ["w"]),
        "old.txt": ("modified", "changed", ["main"]),
    }


def test_each_step_records_the_tokens_used_so_far(fake_redis, fake_agent_client, project_root) -> None:
    fake_agent_client.behaviors["a"] = lambda _kw: ["@@node: one\n", "Some work. " * 40, "\n@@node: two\n", "More."]
    nodes = [node("one", source="claude_context"), node("two", source="claude_context")]
    plan = blueprint([agent("a", parent_id=None, nodes=nodes).model_copy(update={"flight_path": ["one", "two"]})])
    run_id, run = run_inline(plan, fake_redis, fake_agent_client, project_root)
    a = run.agents[0] if hasattr(run, "agents") else run["a"]
    steps = a.entered_nodes
    assert [s.node_id for s in steps] == ["one", "two"]
    assert all(s.tokens_before is not None for s in steps)
    assert steps[0].tokens_before <= steps[1].tokens_before <= a.input_tokens + a.output_tokens
    save_run(fake_redis, run_id, project_root)


def test_steps_from_before_have_no_tokens() -> None:
    assert EnteredNode.model_validate({"node_id": "a", "at": "x"}).tokens_before is None


def test_what_an_agent_wrote_stays_readable(fake_redis, project_root) -> None:
    api = TestClient(app, base_url="http://localhost:8000")
    _run(fake_redis, project_root, {"w": ""}, status="executing")
    mirror = Mirror(fake_redis)
    mirror.write_node(R, "w", status="executing", kept_text="| the | draft |")
    url = f"/api/runs/{R}/agents/w/written"
    assert api.get(url).json() == {"text": "| the | draft |"}
    mirror.write_node(R, "w", status="completed", result="All of it.", kept_text="")
    assert api.get(url).json() == {"text": "All of it."}
    assert api.get(f"/api/runs/{R}/agents/nobody/written").status_code == 404
    assert api.get(url, headers={"host": "evil.example"}).status_code == 403
    mirror.write_run(R, status="completed")
    assert api.get(f"/api/runs/{R}/changes").json()["changes"] == []


def test_changes_count_lines_and_list_what_isnt_written_yet(fake_redis, project_root) -> None:
    (project_root / "old.txt").write_text("one\ntwo\nthree\n")
    _run(
        fake_redis,
        project_root,
        {"w": f"{block('new.txt', 'a' + chr(10) + 'b')}\n{block('old.txt', 'one' + chr(10) + '++2' + chr(10) + '--3' + chr(10) + 'four')}"},
        read={"w": ["old.txt"]},
    )
    listed = list_changes(fake_redis, R, project_root)
    assert listed.changes == []
    assert [(c.path, c.operation, c.added, c.removed) for c in listed.pending] == [("new.txt", "create", 2, 0), ("old.txt", "modify", 3, 2)]

    new, old = review_files(fake_redis, R, project_root).files
    _apply(fake_redis, project_root, old)
    listed = list_changes(fake_redis, R, project_root)
    assert [(c.path, c.added, c.removed) for c in listed.changes] == [("old.txt", 3, 2)]
    assert [c.path for c in listed.pending] == ["new.txt"]

    # Changed since: still one entry, not proposed again.
    (project_root / "old.txt").write_text("mine")
    listed = list_changes(fake_redis, R, project_root)
    assert [(c.path, c.now) for c in listed.changes] == [("old.txt", "changed")] and [c.path for c in listed.pending] == ["new.txt"]


def test_a_file_created_before_lines_were_recorded_is_counted_while_unchanged(fake_redis, project_root) -> None:
    _run(fake_redis, project_root, {"w": block("a.txt", "1" + chr(10) + "2")})
    _apply(fake_redis, project_root, *review_files(fake_redis, R, project_root).files)
    mirror = Mirror(fake_redis)
    mirror.write_applied(R, [f.model_copy(update={"added": None, "removed": None}) for f in mirror.read_applied(R)])
    assert [(c.added, c.removed) for c in list_changes(fake_redis, R, project_root).changes] == [(2, 0)]
    (project_root / "a.txt").write_text("mine")
    assert [(c.added, c.removed) for c in list_changes(fake_redis, R, project_root).changes] == [(None, None)]
