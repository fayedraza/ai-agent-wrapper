"""Story 2.4: a run of a plan made from an approved spec."""

from __future__ import annotations

import json

from langgraph.checkpoint.memory import InMemorySaver

from brain.claude_model import ResolvedModel
from brain.meta_planner.models import SpecCapability, SpecQuestion, TaskSpec
from engine.mirror import Mirror
from engine.plan_store import load_plan, save_plan
from engine.resume import plan_resume
from engine.runs import get_run, start_run
from engine.saved_runs import import_if_missing, save_run
from tests.conftest import FakeRedis

from .conftest import agent, agent_client_factory, blueprint

SPEC = TaskSpec(
    why="Readers want to read at night.",
    capabilities=[SpecCapability(id="CAP-1", intent="Dark mode can be turned on.", success="The page turns dark.")],
    questions=[SpecQuestion(question="Which color?", ask_during_run=True)],
)


def _start(fake_redis, client, project_root, plan_id: str) -> str:
    return start_run(
        plan_id,
        [],
        redis_client=fake_redis,
        project_root=project_root,
        model=ResolvedModel("m1", "test"),
        make_client=agent_client_factory(client),
        checkpointer=InMemorySaver(),
        launch=lambda task: task(),
    )


def _plan(spec: TaskSpec | None = SPEC):
    build = agent("a", parent_id=None).model_copy(
        update={"story": "Adds the switch.", "acceptance_criteria": ["Given a page, it turns dark"], "covers": ["CAP-1"]}
    )
    check = agent("b", depends_on=["a"]).model_copy(update={"task_type": "review"})
    return blueprint([build, check]).model_copy(update={"spec": spec})


def _message(client, agent_id: str) -> str:
    return client.calls_for(agent_id)[0]["messages"][0]["content"]


def test_agents_get_the_spec_and_a_resumed_run_keeps_it(fake_redis, fake_agent_client, project_root) -> None:
    def fail(_kwargs):
        raise RuntimeError("broken")

    fake_agent_client.behaviors["b"] = fail
    run_id = _start(fake_redis, fake_agent_client, project_root, save_plan(fake_redis, _plan()))

    first = _message(fake_agent_client, "a")
    assert "CAP-1: Dark mode can be turned on. Success: The page turns dark." in first
    assert "Your story:\nAdds the switch." in first
    assert "Not decided yet:\n- Which color?" in first

    fake_agent_client.behaviors.clear()
    fake_agent_client.calls.clear()
    resumed = plan_resume(fake_redis, run_id, set(), project_root, "m1")
    new_id = _start(fake_redis, fake_agent_client, project_root, resumed.plan_id)

    assert get_run(fake_redis, new_id).status == "completed"
    # a was kept, and b still gets its criteria.
    assert "a:\n- Given a page, it turns dark" in _message(fake_agent_client, "b")


def test_without_a_spec_agents_are_told_nothing_new(fake_redis, fake_agent_client, project_root) -> None:
    _start(fake_redis, fake_agent_client, project_root, save_plan(fake_redis, _plan(spec=None)))

    assert "spec" not in _message(fake_agent_client, "a").lower()
    assert "Adds the switch" not in _message(fake_agent_client, "a")


def test_a_saved_run_keeps_the_spec_without_its_secrets(fake_redis, fake_agent_client, project_root) -> None:
    key = "sk-ant-api03-" + "a1B2" * 20
    spec = SPEC.model_copy(update={"constraints": [f"Use {key}"]})
    run_id = _start(fake_redis, fake_agent_client, project_root, save_plan(fake_redis, _plan(spec)))

    folder = project_root / save_run(fake_redis, run_id, project_root)

    text = (folder / "run.md").read_text()
    assert "## Spec" in text and "**CAP-1:** Dark mode can be turned on." in text
    assert key not in text and key not in (folder / "run.json").read_text()
    elsewhere = FakeRedis()
    import_if_missing(elsewhere, run_id, project_root)
    opened = Mirror(elsewhere).read_plan(run_id)
    assert opened.spec.capabilities == SPEC.capabilities
    assert opened.agents[0].story == "Adds the switch."


def test_plans_and_saved_runs_from_before_specs_still_load(fake_redis, fake_agent_client, project_root) -> None:
    plan_id = save_plan(fake_redis, _plan(spec=None))
    run_id = _start(fake_redis, fake_agent_client, project_root, plan_id)

    def older(plan: dict) -> dict:
        for name in ("spec", "uncovered_capabilities"):
            plan.pop(name)
        for one in plan["agents"]:
            for name in ("story", "acceptance_criteria", "covers"):
                one.pop(name)
        return plan

    fake_redis.set(f"plan:{plan_id}", json.dumps(older(load_plan(fake_redis, plan_id).model_dump())))
    assert load_plan(fake_redis, plan_id).spec is None

    path = project_root / save_run(fake_redis, run_id, project_root) / "run.json"
    saved = json.loads(path.read_text())
    older(saved["plan"])
    path.write_text(json.dumps(saved))
    elsewhere = FakeRedis()
    import_if_missing(elsewhere, run_id, project_root)
    assert Mirror(elsewhere).read_plan(run_id).spec is None
