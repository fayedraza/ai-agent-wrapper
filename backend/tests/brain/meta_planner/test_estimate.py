"""Unit tests for `brain.meta_planner.estimate`: the plan-wide pre-run
token, time and cost estimate (I/O matrix of spec-estimate-accuracy)."""

import json
import math
import statistics
from pathlib import Path

import pytest

from brain.meta_planner.estimate import (
    CHARS_PER_TOKEN,
    FLAT_NODE_TOKENS,
    INPUT_TOKENS_PER_SECOND,
    OUTPUT_TOKENS,
    OUTPUT_TOKENS_PER_SECOND,
    RESULT_CHARS_PER_OUTPUT_TOKEN,
    TOOL_CALLS_PRICE_SHARE,
    TOOL_CALLS_SECONDS,
    TOOL_CALLS_TOKENS,
    UNKNOWN_TOOLS_TOKENS,
    OVERHEAD_TOKENS,
    estimate_plan,
    prices_for,
    scaled_output,
)
from brain.meta_planner.models import AgentSpec, DagBlueprint, Node
from brain.meta_planner.preflight import PreflightDecision, apply_decisions
from brain.meta_planner.prompt_limits import MAX_EMBEDDED_CHARS, MAX_FILE_CHARS
from dynamic_tools.models import ServerSummary, ServerTool

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_runs.json"
NOWHERE = Path("/nonexistent")
MODEL = "claude-opus-5-5"


def _agent(node_id: str, depends_on=(), task_type="plan", nodes=(), responsibility="x") -> AgentSpec:
    return AgentSpec(
        node_id=node_id,
        parent_id=None if node_id == "main" else "main",
        responsibility=responsibility,
        task_type=task_type,
        depends_on=list(depends_on),
        nodes=list(nodes),
    )


def _plan(*agents: AgentSpec, intent: str = "i") -> DagBlueprint:
    return DagBlueprint(intent=intent, agents=list(agents))


def _by_id(plan: DagBlueprint) -> dict[str, AgentSpec]:
    return {a.node_id: a for a in plan.agents}


def _framing_tokens(agent: AgentSpec, intent: str = "i") -> int:
    chars = len(intent) + len(agent.node_id) + len(agent.task_type or "") + len(agent.responsibility)
    return math.ceil(chars / CHARS_PER_TOKEN)


# ---- recorded runs -------------------------------------------------------------
# Real runs (Opus 5.5) as plan shapes and figures: no text, names or paths,
# since the repository is public. The constants were fitted to them.

# From this day agents were told to look facts up with their tools, and the
# last agent to finish the others' work: earlier runs behaved differently.
CURRENT = "2026-12-28"


def _recorded(tmp_path: Path) -> list[tuple[dict, DagBlueprint]]:
    runs = []
    for run in json.loads(FIXTURE.read_text(encoding="utf-8"))["runs"]:
        agents = []
        for a in run["agents"]:
            nodes = [Node(node_id=f"o{i}", topic="t", source="claude_context", required=True) for i in range(a["other_nodes"])]
            for i, chars in enumerate(a["file_chars"]):
                (tmp_path / f"f{chars}").write_text("x" * chars, encoding="utf-8")
                nodes.append(Node(node_id=f"f{i}", topic="t", source="codebase_file", source_ref=f"f{chars}", required=True))
            nodes += [_server_node(f"s{i}", chars) for i, chars in enumerate(a["server_tool_chars"])]
            agents.append(
                _agent(a["id"], a["depends_on"], a["task_type"], nodes, "x" * max(1, a["text_chars"])).model_copy(
                    update={"parent_id": None if a["id"] == "a0" else "a0"}
                )
            )
        runs.append((run, _plan(*agents, intent="x" * run["intent_chars"])))
    return runs


def _server_node(name: str, tool_chars: int = 0) -> Node:
    tools = [ServerTool(name="t", description="x" * tool_chars)] if tool_chars else []
    server = ServerSummary(name=name, scope="run", tools=tools)
    return Node(node_id=name, topic="t", source="mcp", source_ref=name, required=True, mcp_server=server)


def _used(recorded: dict) -> int:
    return recorded["actual"]["input_tokens"] + recorded["actual"]["output_tokens"]


@pytest.fixture
def compared(tmp_path: Path) -> list[tuple[dict, AgentSpec]]:
    """Every agent of a current run that finished, with its estimate."""
    pairs = []
    for run, plan in _recorded(tmp_path):
        if run["recorded"] >= CURRENT:
            estimated = _by_id(estimate_plan(plan, tmp_path, MODEL))
            pairs += [(a, estimated[a["id"]]) for a in run["agents"] if a["actual"]]
    assert len(pairs) >= 60
    return pairs


def _miss(ratio: float) -> float:
    return max(ratio, 1 / ratio)


def test_most_recorded_agents_are_estimated_within_1_5x_and_none_far_off(compared) -> None:
    tokens = [_miss(e.estimated_tokens / _used(a)) for a, e in compared]
    seconds = [_miss(e.estimated_duration_seconds / a["actual"]["seconds"]) for a, e in compared]
    assert sum(m <= 1.5 for m in tokens) / len(tokens) >= 0.75
    assert sum(m <= 1.5 for m in seconds) / len(seconds) >= 0.6
    # A tool-using agent was once estimated 64x too low.
    assert max(tokens) <= 3
    # The smallest builder took 27 s; a typical one takes about three minutes.
    assert max(seconds) <= 7


def test_the_recorded_agents_are_estimated_without_bias(compared) -> None:
    assert statistics.median(e.estimated_tokens / _used(a) for a, e in compared) == pytest.approx(1, abs=0.15)
    assert statistics.median(
        e.estimated_duration_seconds / a["actual"]["seconds"] for a, e in compared
    ) == pytest.approx(1, abs=0.15)


def test_every_completed_current_run_is_estimated_within_1_7x(tmp_path: Path) -> None:
    checked = 0
    for run, plan in _recorded(tmp_path):
        if run["status"] != "completed" or run["recorded"] < CURRENT:
            continue
        estimated = _by_id(estimate_plan(plan, tmp_path, MODEL))
        ran = [a for a in run["agents"] if a["actual"]]
        ratio = sum(estimated[a["id"]].estimated_tokens for a in ran) / sum(_used(a) for a in ran)
        assert _miss(ratio) <= 1.7, run["run"]
        checked += 1
    assert checked >= 7


def test_the_recorded_runs_hold_no_text() -> None:
    """The repository is public: only shapes, figures, dates and types."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for run in data["runs"]:
        assert set(run) == {"run", "recorded", "status", "intent_chars", "agents"}
        for a in run["agents"]:
            texts = [a["id"], *a["depends_on"]]
            assert all(text[0] == "a" and text[1:].isdigit() for text in texts)
            assert a["task_type"] is None or a["task_type"] in OUTPUT_TOKENS


# ---- per-agent input and output -------------------------------------------------


def test_agent_with_no_required_nodes_costs_overhead_and_output() -> None:
    agent = _agent("main", task_type="research")

    result = estimate_plan(_plan(agent), NOWHERE, MODEL).agents[0]

    input_tokens = OVERHEAD_TOKENS + _framing_tokens(agent)
    output = OUTPUT_TOKENS["research"]
    assert result.flight_path == []
    assert result.estimated_tokens == input_tokens + output
    assert result.estimated_duration_seconds == pytest.approx(
        input_tokens / INPUT_TOKENS_PER_SECOND + output / OUTPUT_TOKENS_PER_SECOND
    )
    assert result.estimated_tokens > 0


def test_missing_task_type_uses_default_allowance() -> None:
    agent = _agent("main", task_type=None)

    result = estimate_plan(_plan(agent), NOWHERE, MODEL).agents[0]

    assert result.estimated_tokens == OVERHEAD_TOKENS + _framing_tokens(agent) + 8_000


def test_nodes_without_a_file_cost_their_line(make_node) -> None:
    """An MCP node no server was found for is only a line too: the agent
    isn't given any tools for it."""
    nodes = [
        make_node("ctx", required=True),
        make_node("tool", required=True, source="mcp"),
        make_node("unused", required=False, source="mcp"),
        make_node("docs", required=True, source="local_docs", source_ref=None),
    ]
    bare = _agent("main", task_type="research")
    with_nodes = bare.model_copy(update={"nodes": nodes})

    before, after = (estimate_plan(_plan(a), NOWHERE, MODEL).agents[0] for a in (bare, with_nodes))

    assert after.estimated_tokens - before.estimated_tokens == 3 * FLAT_NODE_TOKENS
    assert after.flight_path == ["ctx", "tool", "docs"]


def _added(task_type: str, *nodes: Node) -> tuple[int, float, float]:
    """Tokens, seconds and dollars these nodes add beyond their own lines."""
    bare = _agent("main", task_type=task_type)
    before, after = (
        estimate_plan(_plan(a), NOWHERE, MODEL).agents[0] for a in (bare, bare.model_copy(update={"nodes": list(nodes)}))
    )
    return (
        after.estimated_tokens - before.estimated_tokens - len(nodes) * FLAT_NODE_TOKENS,
        after.estimated_duration_seconds - before.estimated_duration_seconds,
        after.estimated_cost_usd - before.estimated_cost_usd,
    )


def test_an_agent_that_looks_things_up_is_charged_for_its_tool_calls() -> None:
    tokens, seconds, dollars = _added("research", _server_node("github"))
    assert tokens == UNKNOWN_TOOLS_TOKENS + TOOL_CALLS_TOKENS
    # The calls take their own time, not the time of reading that much once.
    assert TOOL_CALLS_SECONDS < seconds < TOOL_CALLS_SECONDS + 5
    # Sent again between calls, it is mostly read from the cache.
    full = UNKNOWN_TOOLS_TOKENS + FLAT_NODE_TOKENS + TOOL_CALLS_TOKENS * TOOL_CALLS_PRICE_SHARE
    assert dollars == pytest.approx(full * prices_for(MODEL)[0] / 1_000_000)


def test_a_second_server_adds_its_tools_not_as_many_calls_again() -> None:
    one, two = _added("research", _server_node("a"))[0], _added("research", _server_node("a"), _server_node("b"))[0]
    assert two - one == UNKNOWN_TOOLS_TOKENS
    # Two nodes for one server give it once.
    again = _server_node("a").model_copy(update={"node_id": "a2"})
    assert _added("research", _server_node("a"), again)[0] == one


def test_other_agents_are_charged_only_for_being_given_the_tools() -> None:
    assert _added("build", _server_node("github"))[0] == UNKNOWN_TOOLS_TOKENS
    # Tools already listed are counted at their real size.
    assert 1_000 / CHARS_PER_TOKEN < _added("build", _server_node("mine", 1_000))[0] < 1_200 / CHARS_PER_TOKEN


def test_codebase_file_and_resolving_local_docs_count_their_characters(tmp_path: Path, make_node) -> None:
    (tmp_path / "app.py").write_text("x" * 3000, encoding="utf-8")
    (tmp_path / "README.md").write_text("y" * 300, encoding="utf-8")
    nodes = [
        make_node("code", required=True, source="codebase_file", source_ref="app.py"),
        make_node("docs", required=True, source="local_docs", source_ref="README.md"),
    ]
    bare = _agent("main")
    with_files = bare.model_copy(update={"nodes": nodes})

    before, after = (estimate_plan(_plan(a), tmp_path, MODEL).agents[0] for a in (bare, with_files))

    assert after.estimated_tokens - before.estimated_tokens == pytest.approx(3300 / CHARS_PER_TOKEN, abs=1)


def test_huge_file_counts_at_the_engine_cap(tmp_path: Path, make_node) -> None:
    (tmp_path / "huge.py").write_text("x" * 2_000_000, encoding="utf-8")
    (tmp_path / "capped.py").write_text("x" * MAX_FILE_CHARS, encoding="utf-8")

    def estimate(ref: str) -> int:
        node = make_node("f", required=True, source="codebase_file", source_ref=ref)
        return estimate_plan(_plan(_agent("main", nodes=[node])), tmp_path, MODEL).agents[0].estimated_tokens

    assert estimate("huge.py") == estimate("capped.py")


@pytest.mark.parametrize("source", ["codebase_file", "local_docs"])
@pytest.mark.parametrize("ref", ["missing.py", "../outside.py", "foo\x00bar", "x" * 300, "binary.bin"])
def test_binary_or_missing_file_counts_as_a_one_line_note(tmp_path: Path, make_node, ref: str, source: str) -> None:
    (tmp_path / "binary.bin").write_bytes(b"\x00" * 50_000)
    node = make_node("f", required=True, source=source, source_ref=ref)
    bare = _agent("main")

    before = estimate_plan(_plan(bare), tmp_path, MODEL).agents[0].estimated_tokens
    after = estimate_plan(_plan(bare.model_copy(update={"nodes": [node]})), tmp_path, MODEL).agents[0].estimated_tokens

    note = f"### {ref}\n(not readable: missing or outside the project, so not included)"
    assert after - before == pytest.approx(len(note) / CHARS_PER_TOKEN, abs=1)


def test_unrequired_file_is_not_counted(tmp_path: Path, make_node) -> None:
    (tmp_path / "app.py").write_text("x" * 30_000, encoding="utf-8")
    node = make_node("f", required=False, source="codebase_file", source_ref="app.py")
    bare = _agent("main")

    before, after = (
        estimate_plan(_plan(a), tmp_path, MODEL).agents[0].estimated_tokens
        for a in (bare, bare.model_copy(update={"nodes": [node]}))
    )

    assert after == before


# ---- dependencies -------------------------------------------------------------


def test_fan_in_counts_each_dependency_estimated_output() -> None:
    a = _agent("a", task_type="research")
    b = _agent("b", task_type="build")
    c = _agent("c", depends_on=["a", "b"])
    alone = _agent("c")

    with_deps = _by_id(estimate_plan(_plan(_agent("main"), a, b, c), NOWHERE, MODEL))["c"]
    without = _by_id(estimate_plan(_plan(_agent("main"), alone), NOWHERE, MODEL))["c"]

    # Their results, not their reasoning: less than they wrote.
    results = _result_tokens("research", "build")
    assert with_deps.estimated_tokens - without.estimated_tokens == pytest.approx(results, abs=1)
    assert results < OUTPUT_TOKENS["research"] + OUTPUT_TOKENS["build"]


def _result_tokens(*task_types: str) -> float:
    return sum(OUTPUT_TOKENS[t] * RESULT_CHARS_PER_OUTPUT_TOKEN[t] for t in task_types) / CHARS_PER_TOKEN


@pytest.mark.parametrize("task_type", ["test", "coordinate"])
def test_agents_that_work_through_results_write_more_for_more_of_them(task_type: str) -> None:
    def written(builders: int) -> float:
        deps = [_agent(f"d{i}", task_type="build") for i in range(builders)]
        plan = _plan(_agent("main"), *deps, _agent("c", depends_on=[d.node_id for d in deps], task_type=task_type))
        return _output(_by_id(estimate_plan(plan, NOWHERE, MODEL))["c"])

    assert written(4) == pytest.approx(2 * written(2), rel=0.01)
    assert written(0) == pytest.approx(OUTPUT_TOKENS[task_type])


def test_dependency_order_does_not_depend_on_list_order() -> None:
    forward = _plan(_agent("main"), _agent("a", task_type="build"), _agent("c", depends_on=["a"]))
    backward = _plan(_agent("main"), _agent("c", depends_on=["a"]), _agent("a", task_type="build"))

    assert _by_id(estimate_plan(forward, NOWHERE, MODEL)) == _by_id(estimate_plan(backward, NOWHERE, MODEL))


def test_many_dependencies_are_capped_at_the_engine_limit() -> None:
    deps = [_agent(f"d{i}", task_type="build") for i in range(14)]  # 14 x 33.6k chars, over the cap
    c = _agent("c", depends_on=[d.node_id for d in deps])
    alone = _agent("c")

    with_deps = _by_id(estimate_plan(_plan(_agent("main"), *deps, c), NOWHERE, MODEL))["c"]
    without = _by_id(estimate_plan(_plan(_agent("main"), alone), NOWHERE, MODEL))["c"]

    assert with_deps.estimated_tokens - without.estimated_tokens == pytest.approx(MAX_EMBEDDED_CHARS / CHARS_PER_TOKEN, abs=1)


def test_files_and_dependencies_share_the_cap(tmp_path: Path, make_node) -> None:
    (tmp_path / "app.py").write_text("x" * MAX_FILE_CHARS, encoding="utf-8")
    deps = [_agent(f"d{i}", task_type="build") for i in range(12)]  # 403k chars, already over
    node = make_node("f", required=True, source="codebase_file", source_ref="app.py")
    c = _agent("c", depends_on=[d.node_id for d in deps])

    plain = _by_id(estimate_plan(_plan(_agent("main"), *deps, c), tmp_path, MODEL))["c"]
    with_file = _by_id(
        estimate_plan(_plan(_agent("main"), *deps, c.model_copy(update={"nodes": [node]})), tmp_path, MODEL)
    )["c"]

    assert with_file.estimated_tokens == plain.estimated_tokens


def test_resume_counts_a_kept_dependency_at_its_real_length() -> None:
    c = _agent("c", depends_on=["kept"])
    alone = _agent("c")

    resumed = estimate_plan(_plan(c), NOWHERE, MODEL, kept_results={"kept": "r" * 40_000}).agents[0]
    without = estimate_plan(_plan(alone), NOWHERE, MODEL).agents[0]

    assert resumed.estimated_tokens - without.estimated_tokens == pytest.approx(40_000 / CHARS_PER_TOKEN, abs=1)  # ~13.3k


@pytest.mark.parametrize("kept_results", [{"kept": None}, {}])
def test_a_kept_dependency_without_a_result_counts_its_allowance(kept_results) -> None:
    """A kept agent whose result is missing counts as its planned output,
    not as nothing."""
    original = _plan(_agent("kept", task_type="build"), _agent("c", depends_on=["kept"]))
    to_run = _plan(_agent("c", depends_on=["kept"]))

    resumed = estimate_plan(to_run, NOWHERE, MODEL, kept_results=kept_results, planned=original).agents[0]
    as_planned = _by_id(estimate_plan(original, NOWHERE, MODEL))["c"]

    assert resumed.estimated_tokens == as_planned.estimated_tokens


def test_a_repeated_dependency_counts_once() -> None:
    once = _plan(_agent("main"), _agent("a", task_type="build"), _agent("c", depends_on=["a"]))
    twice = _plan(_agent("main"), _agent("a", task_type="build"), _agent("c", depends_on=["a", "a"]))

    assert _by_id(estimate_plan(twice, NOWHERE, MODEL))["c"].estimated_tokens == (
        _by_id(estimate_plan(once, NOWHERE, MODEL))["c"].estimated_tokens
    )


def test_each_file_is_read_once_per_estimate(tmp_path: Path, make_node, monkeypatch) -> None:
    import brain.meta_planner.estimate as estimate

    (tmp_path / "shared.py").write_text("x" * 900, encoding="utf-8")
    shared = make_node("f", required=True, source="codebase_file", source_ref="shared.py")
    plan = _plan(_agent("main", nodes=[shared]), _agent("a", nodes=[shared]), _agent("b", nodes=[shared]))
    reads: list[Path] = []
    real = estimate._read_chars
    monkeypatch.setattr(estimate, "_read_chars", lambda path: reads.append(path) or real(path))

    estimate_plan(plan, tmp_path, MODEL, planned=plan)

    assert len(reads) == 1


# ---- aggregates -------------------------------------------------------------------


def test_run_duration_is_the_longest_path_and_tokens_and_cost_are_sums() -> None:
    plan = estimate_plan(
        _plan(
            _agent("main", depends_on=["a", "b"]),
            _agent("a", task_type="build"),
            _agent("b", task_type="research"),
        ),
        NOWHERE,
        MODEL,
    )
    agents = _by_id(plan)

    longest = max(agents["a"].estimated_duration_seconds, agents["b"].estimated_duration_seconds)
    assert plan.aggregate_estimated_duration_seconds == pytest.approx(longest + agents["main"].estimated_duration_seconds)
    assert plan.aggregate_estimated_duration_seconds < sum(a.estimated_duration_seconds for a in plan.agents)
    assert plan.aggregate_estimated_tokens == sum(a.estimated_tokens for a in plan.agents)
    assert plan.aggregate_estimated_cost_usd == pytest.approx(sum(a.estimated_cost_usd for a in plan.agents))


def _two_tool_plan(make_node) -> DagBlueprint:
    """A (plan, two tools of 500 tokens each) and B, which depends on A."""
    tools = [
        make_node("t1", required=True, source="mcp", source_ref="one"),
        make_node("t2", required=True, source="mcp", source_ref="two"),
    ]
    return estimate_plan(
        _plan(_agent("main", depends_on=["a"]), _agent("a", task_type="plan", nodes=tools)), NOWHERE, MODEL
    )


def _decide(plan: DagBlueprint, rejected: set[str]) -> DagBlueprint:
    decisions = [
        PreflightDecision(agent_id="a", node_id=node_id, approved=node_id not in rejected) for node_id in ("t1", "t2")
    ]
    return apply_decisions(plan, decisions, NOWHERE, model=MODEL)


def _output(agent: AgentSpec) -> float:
    """An agent's output, from its estimate: total minus input."""
    in_price, out_price = prices_for(MODEL)
    return (agent.estimated_cost_usd * 1_000_000 - agent.estimated_tokens * in_price) / (out_price - in_price)


def test_approving_everything_keeps_the_plan_estimates(make_node) -> None:
    plan = _two_tool_plan(make_node)

    assert _decide(plan, set()) == plan


def test_rejecting_half_the_context_shrinks_output_and_dependents(make_node) -> None:
    plan = _two_tool_plan(make_node)

    approved = _decide(plan, {"t1"})

    allowance = OUTPUT_TOKENS["plan"]
    before, after = _by_id(plan), _by_id(approved)
    assert _output(after["a"]) == pytest.approx(0.75 * allowance)
    # B's input drops by the result of the quarter A no longer writes.
    dropped = before["main"].estimated_tokens - after["main"].estimated_tokens
    assert dropped == pytest.approx(0.25 * _result_tokens("plan"), abs=1)
    assert approved.aggregate_estimated_tokens < plan.aggregate_estimated_tokens
    assert approved.aggregate_estimated_duration_seconds < plan.aggregate_estimated_duration_seconds
    assert approved.aggregate_estimated_cost_usd < plan.aggregate_estimated_cost_usd


def test_rejecting_every_node_halves_the_output(make_node) -> None:
    approved = _decide(_two_tool_plan(make_node), {"t1", "t2"})

    assert _output(_by_id(approved)["a"]) == pytest.approx(0.5 * OUTPUT_TOKENS["plan"])


def test_decisions_are_measured_against_the_original_plan(make_node) -> None:
    """The baseline is the original plan. Measured against an
    already-approved (filtered) plan, the lost context would not show."""
    plan = _two_tool_plan(make_node)
    approved = _decide(plan, {"t1"})
    again = [PreflightDecision(agent_id="a", node_id="t2", approved=True)]

    assert _decide(plan, {"t1"}) == approved
    assert _output(_by_id(approved)["a"]) == pytest.approx(0.75 * OUTPUT_TOKENS["plan"])
    # Against the filtered plan, nothing looks rejected.
    filtered = apply_decisions(approved, again, NOWHERE, model=MODEL)
    assert _output(_by_id(filtered)["a"]) == pytest.approx(OUTPUT_TOKENS["plan"])
    assert filtered != approved
    # Naming the original plan as the baseline gives the original's result.
    assert apply_decisions(approved, again, NOWHERE, model=MODEL, planned=plan) == approved


def test_scaled_output_bounds() -> None:
    assert scaled_output(8_000, 0, 0) == 8_000  # no required nodes
    assert scaled_output(8_000, 1_000, 1_000) == 8_000  # nothing rejected
    assert scaled_output(8_000, 2_000, 1_000) == 8_000  # an optional node opted in
    assert scaled_output(8_000, 500, 1_000) == 6_000
    assert scaled_output(8_000, 0, 1_000) == 4_000


# ---- cost -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "prices"),
    [
        ("claude-opus-5-5", (4.0, 20.0)),
        ("claude-opus-5", (5.0, 25.0)),
        ("claude-opus-4-7", (5.0, 25.0)),
        ("claude-sonnet-5-5", (2.0, 10.0)),
        ("claude-sonnet-5", (2.0, 10.0)),
        ("claude-sonnet-4-5-20250929", (3.0, 15.0)),
        ("us.anthropic.claude-sonnet-4-6-v1:0", (3.0, 15.0)),
        ("claude-haiku-5-5", (0.10, 0.50)),
        ("claude-haiku-4-5@20251001", (1.0, 5.0)),
        ("claude-foo", (4.0, 20.0)),
    ],
)
def test_prices_by_model(model: str, prices: tuple[float, float]) -> None:
    assert prices_for(model) == prices


def test_cost_uses_the_model_input_and_output_prices() -> None:
    agent = _agent("main", task_type="research")

    sonnet = estimate_plan(_plan(agent), NOWHERE, "claude-sonnet-5-5").agents[0]
    unknown = estimate_plan(_plan(agent), NOWHERE, "claude-foo").agents[0]

    input_tokens = OVERHEAD_TOKENS + _framing_tokens(agent)
    output = OUTPUT_TOKENS["research"]
    assert sonnet.estimated_cost_usd == pytest.approx((input_tokens * 2 + output * 10) / 1_000_000)
    assert unknown.estimated_cost_usd == pytest.approx((input_tokens * 4 + output * 20) / 1_000_000)
    assert sonnet.estimated_tokens == unknown.estimated_tokens


def test_estimate_is_deterministic(tmp_path: Path) -> None:
    for _, plan in _recorded(tmp_path):
        assert estimate_plan(plan, tmp_path, MODEL) == estimate_plan(plan, tmp_path, MODEL)
