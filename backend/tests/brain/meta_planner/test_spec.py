"""Story 2.4: draft a spec, approve it, and plan agents from it."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest
from anthropic import APIConnectionError
from fastapi.testclient import TestClient

from brain.meta_planner.decompose import MAX_TOKENS, SPEC_PLAN_MAX_TOKENS, SYSTEM_PROMPT, decompose_task
from brain.meta_planner.estimate import CHARS_PER_TOKEN, estimate_plan
from brain.meta_planner.models import (
    AgentSpec,
    DagBlueprint,
    PlannerReply,
    SpecCapability,
    SpecPlannerReply,
    SpecQuestion,
    TaskSpec,
)
from brain.meta_planner.spec import SPEC_PROMPT, SpecReply, draft_spec
from brain.meta_planner.spec_text import MAX_SPEC_CHARS, SpecNotReadyError, agent_brief, ready_spec, render_spec
from engine.plan_store import load_plan
from gateway.main import app, get_anthropic_client, get_claude_dir


def _spec(**changes) -> TaskSpec:
    return TaskSpec(
        **{
            "why": "Readers want to read at night.",
            "capabilities": [
                SpecCapability(id="CAP-1", intent="A reader can turn on dark mode.", success="The page turns dark."),
                SpecCapability(id="CAP-2", intent="The choice is kept.", success="It is still dark after a reload."),
            ],
            "constraints": ["No new packages"],
            "non_goals": ["Themes other than dark"],
            "questions": [SpecQuestion(question="Where is the switch?", answer="In the header")],
            **changes,
        }
    )


def _agent(node_id: str, parent_id: str | None = "main", **changes) -> AgentSpec:
    return AgentSpec(node_id=node_id, parent_id=parent_id, responsibility=f"{node_id} work", **changes)


def _plan(*agents: AgentSpec) -> DagBlueprint:
    return DagBlueprint(intent="add dark mode", agents=list(agents))


@pytest.fixture
def api(claude_dir: Path) -> TestClient:
    app.dependency_overrides[get_claude_dir] = lambda: claude_dir
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_claude_dir, None)
        app.dependency_overrides.pop(get_anthropic_client, None)


# --- drafting ---------------------------------------------------------------


def test_a_draft_has_ids_and_open_questions(project_root: Path, make_fake_client) -> None:
    (project_root / "app.py").write_text("print('hello')", encoding="utf-8")
    (project_root / ".env").write_text("KEY=very-secret", encoding="utf-8")
    client = make_fake_client(
        output=SpecReply(
            why=" Readers want\nto read at night. ",
            capabilities=[
                {"intent": "Dark mode", "success": "It turns dark"},
                {"intent": " ", "success": ""},
                {"intent": "Kept", "success": "Dark after a reload"},
            ],
            constraints=["No new packages", "  "],
            questions=["Where is the switch?"],
        )
    )

    spec = draft_spec("add dark mode", project_root, client, model="m")

    assert spec.why == "Readers want to read at night."
    assert [(c.id, c.intent) for c in spec.capabilities] == [("CAP-1", "Dark mode"), ("CAP-2", "Kept")]
    assert spec.constraints == ["No new packages"]
    assert spec.questions == [SpecQuestion(question="Where is the switch?")]
    (call,) = client.messages.calls
    assert (call["system"], call["output_format"], call["model"]) == (SPEC_PROMPT, SpecReply, "m")
    sent = call["messages"][0]["content"]
    assert "app.py" in sent and "add dark mode" in sent
    assert "very-secret" not in sent


def test_draft_endpoint_writes_nothing(api, claude_dir, make_fake_client, fake_redis) -> None:
    client = make_fake_client(output=SpecReply(why="w", capabilities=[{"intent": "i", "success": "s"}]))
    app.dependency_overrides[get_anthropic_client] = lambda: client

    response = api.post("/api/meta-planner/spec", json={"intent": "x"})

    assert response.status_code == 200
    assert response.json()["capabilities"] == [{"id": "CAP-1", "intent": "i", "success": "s"}]
    assert [p.name for p in claude_dir.parent.iterdir()] == [".claude"]
    assert list(claude_dir.iterdir()) == []


def test_draft_endpoint_errors(api, make_fake_client) -> None:
    failing = make_fake_client(error=APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")))
    app.dependency_overrides[get_anthropic_client] = lambda: failing

    blank = api.post("/api/meta-planner/spec", json={"intent": "  "})
    assert (blank.status_code, blank.json()["error_code"]) == (400, "meta_planner.invalid_intent")
    assert failing.messages.calls == []
    down = api.post("/api/meta-planner/spec", json={"intent": "x"})
    assert (down.status_code, down.json()["error_code"]) == (502, "meta_planner.llm_error")


# --- approving ----------------------------------------------------------------


def test_an_approved_spec_is_tidied() -> None:
    ready = ready_spec(
        _spec(
            constraints=[" No new\npackages ", " "],
            questions=[
                SpecQuestion(question="Color?", answer="old answer", ask_during_run=True),
                SpecQuestion(question=" "),
            ],
        )
    )

    assert ready.constraints == ["No new packages"]
    assert ready.questions == [SpecQuestion(question="Color?", answer="", ask_during_run=True)]
    assert "Not decided yet:\n- Color?" in render_spec(ready)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"capabilities": []}, "at least one capability"),
        ({"capabilities": [SpecCapability(id="CAP-1", intent="x", success=" ")]}, "CAP-1 needs both"),
        ({"capabilities": [SpecCapability(id="CAP-1", intent="x", success="y")] * 2}, "id of its own"),
        ({"capabilities": [SpecCapability(id="first", intent="x", success="y")]}, "id of its own"),
        ({"questions": [SpecQuestion(question="Color?", answer=" ")]}, "Answer each open question"),
        ({"constraints": ["x" * MAX_SPEC_CHARS]}, "too long"),
    ],
)
def test_a_spec_that_is_not_ready(changes, message) -> None:
    with pytest.raises(SpecNotReadyError, match=message):
        ready_spec(_spec(**changes))


# --- planning ------------------------------------------------------------------


def test_planning_from_a_spec_adds_stories_and_coverage(project_root: Path, make_fake_client) -> None:
    client = make_fake_client(
        output=_plan(
            _agent("main", None, covers=["CAP-9"]),
            _agent("ui", story=" Adds the\nswitch. ", acceptance_criteria=["Given a page, ...", " "], covers=["cap-1", "CAP-7"]),
        )
    )

    plan = decompose_task("add dark mode", project_root, client, spec=_spec())

    main, ui = plan.agents
    assert (ui.story, ui.acceptance_criteria, ui.covers) == ("Adds the switch.", ["Given a page, ..."], ["CAP-1"])
    assert main.covers == []
    assert plan.spec == _spec()
    assert plan.uncovered_capabilities == ["CAP-2"]
    (call,) = client.messages.calls
    assert (call["output_format"], call["max_tokens"]) == (SpecPlannerReply, SPEC_PLAN_MAX_TOKENS)
    assert call["system"].startswith(SYSTEM_PROMPT) and "acceptance_criteria" in call["system"]
    assert render_spec(_spec()) in call["messages"][0]["content"]


def test_without_a_spec_the_request_and_plan_are_as_before(project_root: Path, make_fake_client) -> None:
    client = make_fake_client(output=_plan(_agent("main", None, story="made up", covers=["CAP-1"])))

    plan = decompose_task("add dark mode", project_root, client)

    (call,) = client.messages.calls
    assert (call["output_format"], call["max_tokens"], call["system"]) == (PlannerReply, MAX_TOKENS, SYSTEM_PROMPT)
    assert call["messages"][0]["content"].endswith("---\n\nDeveloper intent:\nadd dark mode")
    assert (plan.spec, plan.uncovered_capabilities, plan.agents[0].story, plan.agents[0].covers) == (None, [], "", [])


def test_the_spec_reply_schema_only_adds_the_story_fields() -> None:
    ordinary, with_spec = (m.model_json_schema()["$defs"] for m in (PlannerReply, SpecPlannerReply))
    added = set(with_spec["PlannerReplyStoryAgent"]["properties"]) - set(ordinary["PlannerReplyAgent"]["properties"])
    assert added == {"story", "acceptance_criteria", "covers"}
    # The API refuses a grammar that is too large.
    assert len(json.dumps(SpecPlannerReply.model_json_schema())) < 7000


def test_the_sdk_accepts_the_larger_limit_without_streaming() -> None:
    import anthropic

    anthropic.Anthropic(api_key="x")._calculate_nonstreaming_timeout(SPEC_PLAN_MAX_TOKENS, None)


def test_decompose_endpoint_keeps_the_spec_with_the_plan(api, make_fake_client, fake_redis) -> None:
    client = make_fake_client(output=_plan(_agent("main", None, covers=["CAP-1", "CAP-2"])))
    app.dependency_overrides[get_anthropic_client] = lambda: client

    response = api.post("/api/meta-planner/decompose", json={"intent": "add dark mode", "spec": _spec().model_dump()})

    assert response.status_code == 200
    assert response.json()["uncovered_capabilities"] == []
    assert load_plan(fake_redis, response.json()["plan_id"]).spec == _spec()


def test_decompose_endpoint_refuses_unanswered_questions(api, make_fake_client) -> None:
    client = make_fake_client()
    app.dependency_overrides[get_anthropic_client] = lambda: client
    spec = _spec(questions=[SpecQuestion(question="Color?")])

    response = api.post("/api/meta-planner/decompose", json={"intent": "x", "spec": spec.model_dump()})

    assert (response.status_code, response.json()["error_code"]) == (400, "meta_planner.invalid_spec")
    assert client.messages.calls == []


# --- what agents are told, and what it costs ------------------------------------


def test_checking_agents_get_the_criteria_of_the_agents_they_check() -> None:
    build = _agent("ui", acceptance_criteria=["Given a page, it turns dark"], covers=["CAP-1"], task_type="build")
    test = _agent("tests", depends_on=["ui"], task_type="test")
    docs = _agent("docs", depends_on=["ui"], task_type="document")
    plan = _plan(_agent("main", None), build, test, docs).model_copy(update={"spec": _spec()})

    assert "Your work is done when:\n- Given a page, it turns dark" in agent_brief(plan, build)
    assert "ui:\n- Given a page, it turns dark" in agent_brief(plan, test)
    assert "it turns dark" not in agent_brief(plan, docs)
    assert "Decided by the developer:\n- Where is the switch? In the header" in agent_brief(plan, docs)
    assert agent_brief(plan.model_copy(update={"spec": None}), build) is None


def test_the_estimate_counts_the_spec(project_root: Path) -> None:
    plain = _plan(_agent("main", None, task_type="build"))
    with_spec = plain.model_copy(update={"spec": _spec()})

    before, after = (estimate_plan(p, project_root, "claude-opus-5-5").agents[0].estimated_tokens for p in (plain, with_spec))

    brief = agent_brief(with_spec, with_spec.agents[0])
    assert after - before == pytest.approx(len(brief) / CHARS_PER_TOKEN, abs=1)
