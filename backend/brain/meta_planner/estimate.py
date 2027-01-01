"""Pre-run token, time and cost estimate for a whole plan.

Deterministic: the same plan, project and model always give the same
figures. No LLM call and no token-counting API call; nothing is learned from
history. The formula copies how the engine builds each agent's call
(`engine.agent_call.build_user_message`), so a dependency's estimated output
is part of its dependents' input.

Per agent:
- input = a fixed system-prompt-and-framing figure, plus the intent and the
  agent's id, type and responsibility, the approved spec and its story if
  the plan was made from one, plus each required file (capped like
  the engine caps it), plus a line for every other required node, plus each
  direct dependency's estimated result (or, when resuming, a kept agent's
  real one). A result is shorter than the output it came from: reasoning
  isn't passed on. Results and files together are capped at the engine's
  prompt limit.
- tools = what each MCP server the agent is given adds to its input: its
  tools' descriptions, and for an agent that looks things up, the calls,
  each of which sends the whole conversation again.
- output = an allowance per task type, or for an agent that works through
  the others' results (tests, the final combining) a share of what it is
  given; scaled by the share of its planned context the agent keeps after
  Pre-Flight: allowance x (0.5 + 0.5 x kept / planned).
- time = input at a reading rate + output at a writing rate + the tool
  calls.
- cost = input and output at the run's model's own prices; input sent again
  between tool calls is mostly read from the cache, so it costs less.

For the plan: tokens and cost are sums; duration is the longest path through
`depends_on`, since independent agents run in parallel.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from .flight_path import resolve_under_project, select_flight_path
from .models import AgentSpec, DagBlueprint
from .prompt_limits import MAX_EMBEDDED_CHARS, MAX_FILE_CHARS
from .spec_text import agent_brief

# All figures below are fitted to the recorded runs in
# tests/brain/meta_planner/fixtures/recorded_runs.json (Opus 5.5).

# Characters of code and prose per token.
CHARS_PER_TOKEN = 2.5

# The agent system prompt and the user message's own framing, in tokens.
OVERHEAD_TOKENS = 1_200

# A required node with no file to read: its line in the context list.
FLAT_NODE_TOKENS = 50
# How much such a node weighs against files when some of an agent's context
# is decided away: the work of drawing on it, not only its line.
FLAT_NODE_WEIGHT = 500

# What an agent writes, reasoning included, by task type.
OUTPUT_TOKENS: dict[str | None, int] = {
    "research": 5_000,
    "plan": 8_000,
    "build": 21_000,
    "test": 30_000,
    "review": 12_500,
    "coordinate": 3_500,
    "document": 7_500,
}
# Plans from before task types existed.
DEFAULT_OUTPUT_TOKENS = 8_000

# Agents that work through everything they are given write more the more
# that is: tokens written per character of dependency results. Used instead
# of the allowance when the agent has dependencies.
OUTPUT_PER_DEPENDENCY_CHAR: dict[str | None, float] = {"test": 0.28, "coordinate": 0.14}

# How much of an agent's output its dependents are sent, in characters per
# output token. Reasoning stays behind, so it is well under CHARS_PER_TOKEN.
RESULT_CHARS_PER_OUTPUT_TOKEN: dict[str | None, float] = {
    "research": 1.8,
    "plan": 2.0,
    "build": 1.6,
    "test": 1.15,
    "review": 1.2,
    "coordinate": 1.75,
    "document": 2.25,
}
DEFAULT_RESULT_CHARS_PER_OUTPUT_TOKEN = 1.8

# A server whose tools aren't known until it starts: their descriptions.
UNKNOWN_TOOLS_TOKENS = 12_000
# What an agent that looks things up spends on calling tools, in all:
# recorded once at 9 calls (182k) and once at 22 (400k), so a rough middle.
TOOL_CALLS_TOKENS = 280_000
TOOL_CALLS_SECONDS = 25.0
TOOL_USING_TYPES = frozenset({"research"})
# Of that input, most is read from the prompt cache at a tenth of the price
# and the rest is written to it: about half the full price together.
TOOL_CALLS_PRICE_SHARE = 0.5

# Reading input is fast; writing is what takes the time.
INPUT_TOKENS_PER_SECOND = 6_500.0
OUTPUT_TOKENS_PER_SECOND = 125.0

# Dollars per million tokens, (input, output).
_PRICES: dict[str, tuple[float, float]] = {
    # Anthropic Claude
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-opus-4-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-sonnet-4-5": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
    # Google Gemini
    "gemini-3.8-flash": (0.50, 3.0),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-3-pro-preview": (2.0, 12.0),
    "gemini-3-pro": (2.0, 12.0),
    "gemini-3-flash-preview": (0.50, 3.0),
    "gemini-3-flash": (0.50, 3.0),
    "gemini-2.0-flash": (0.10, 0.40),
    # OpenAI
    "gpt-5.2": (2.50, 10.0),
    "gpt-5": (1.25, 10.0),
    "gpt-5-mini": (0.25, 2.0),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "o3": (2.0, 8.0),
    "o4-mini": (1.10, 4.40),
    # DeepSeek
    "deepseek-r1": (0.55, 2.19),
    "deepseek-chat": (0.27, 1.10),
}
_FALLBACK_PRICES = _PRICES["claude-opus-5-5"]

# A dated or versioned id ("claude-haiku-4-5-20251001", "...@20251001",
# Bedrock's "...-v1:0") and a provider prefix ("us.anthropic.", "anthropic/",
# "google/", "openai/", "models/").
_DATE_OR_VERSION = re.compile(r"(?:[-@]\d{8}.*|-v\d+(?::\d+)?)$")
_PROVIDER_PREFIX = re.compile(r"^.*(?:anthropic[./]|/)")


def prices_for(model: str) -> tuple[float, float]:
    """`(input, output)` dollars per million tokens for `model`. Local Ollama
    tags (`name:tag`) are priced at $0. An unknown hosted model falls back to
    Opus 5.5."""
    raw = model.strip().lower()
    stripped = _PROVIDER_PREFIX.sub("", raw)
    # Ollama tags like "qwen3:32b" or "deepseek-r1:32b" (not Bedrock ":0" suffix)
    if ":" in stripped and not re.search(r"-v\d+:\d+$", stripped):
        return (0.0, 0.0)
    name = _DATE_OR_VERSION.sub("", stripped)
    if name in _PRICES:
        return _PRICES[name]
    if name.startswith("gemini-"):
        if "flash-lite" in name:
            return (0.10, 0.40)
        if "flash" in name:
            return (0.50, 3.0)
        if "pro" in name:
            return (2.0, 12.0)
    return _FALLBACK_PRICES


def _tokens(chars: float) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def output_tokens(agent: AgentSpec, dependency_chars: float = 0) -> int:
    """What the agent writes, given this much of the others' results."""
    share = OUTPUT_PER_DEPENDENCY_CHAR.get(agent.task_type)
    allowance = OUTPUT_TOKENS.get(agent.task_type, DEFAULT_OUTPUT_TOKENS)
    if share is None or dependency_chars <= 0:
        return allowance
    # The final combining never writes less than one that combines nothing.
    least = allowance if agent.task_type == "coordinate" else 0
    return max(least, round(share * min(dependency_chars, MAX_EMBEDDED_CHARS)))


def result_chars(agent: AgentSpec, output: int) -> int:
    """How long a result its dependents are sent, for that much output."""
    per_token = RESULT_CHARS_PER_OUTPUT_TOKEN.get(agent.task_type, DEFAULT_RESULT_CHARS_PER_OUTPUT_TOKEN)
    return round(output * per_token)


def _tool_tokens(agent: AgentSpec) -> tuple[int, int]:
    """`(descriptions, calls)`: the input tokens the agent's MCP servers
    add. A node no server was found for adds nothing."""
    servers = {
        (node.mcp_server.scope, node.mcp_server.name): node.mcp_server
        for node in agent.nodes
        if node.required and node.source == "mcp" and node.mcp_server is not None
    }
    described = sum(
        _tokens(sum(len(tool.model_dump_json()) for tool in server.tools)) if server.tools else UNKNOWN_TOOLS_TOKENS
        for server in servers.values()
    )
    return described, TOOL_CALLS_TOKENS if servers and agent.task_type in TOOL_USING_TYPES else 0


class _Files:
    """Characters of each project file the engine would include, read once
    per estimate."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self._chars: dict[Path, int | None] = {}

    def resolve(self, ref: str) -> Path | None:
        try:
            return resolve_under_project(self.project_root, ref)
        except (OSError, ValueError):
            # e.g. a name too long for the file system
            return None

    def chars(self, path: Path) -> int | None:
        """Capped like the engine caps it; None for a binary or unreadable
        file."""
        if path not in self._chars:
            self._chars[path] = _read_chars(path)
        return self._chars[path]


def _read_chars(path: Path) -> int | None:
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_FILE_CHARS * 4 + 1)
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    return min(len(raw.decode("utf-8", errors="replace")), MAX_FILE_CHARS)


def _one_line_note(target: str) -> int:
    return len(f"### {target}\n(not readable: missing or outside the project, so not included)")


def _node_costs(agent: AgentSpec, files: _Files) -> tuple[int, int, int]:
    """`(embedded file chars, note chars, nodes without a file)` for an
    agent's required nodes. A file node is one the engine sends as a file:
    a `codebase_file` or `local_docs` node with a `source_ref`. One that
    doesn't resolve, or is binary or unreadable, is a one-line note."""
    embedded = notes = flat = 0
    for node in agent.nodes:
        if not node.required:
            continue
        ref = (node.source_ref or "").strip()
        if node.source not in ("codebase_file", "local_docs") or not ref:
            flat += 1
            continue
        resolved = files.resolve(ref)
        chars = None if resolved is None else files.chars(resolved)
        if chars is None:
            notes += _one_line_note(ref)
        else:
            embedded += chars
    return embedded, notes, flat


def _context_tokens(agent: AgentSpec, files: _Files) -> int:
    """What an agent's required nodes weigh, in tokens."""
    embedded, notes, flat = _node_costs(agent, files)
    return _tokens(embedded + notes) + flat * FLAT_NODE_WEIGHT


def scaled_output(allowance: int, kept: int, planned: int) -> int:
    """Expected output for an agent that keeps `kept` of its `planned`
    context tokens: allowance x (0.5 + 0.5 x kept / planned). The full
    allowance when nothing was planned or nothing was rejected."""
    if planned <= 0 or kept >= planned:
        return allowance
    return round(allowance * (0.5 + 0.5 * kept / planned))


def _estimate_agent(
    agent: AgentSpec,
    intent: str,
    dependency_chars: list[int],
    files: _Files,
    prices: tuple[float, float],
    output: int,
    brief_chars: int = 0,
) -> AgentSpec:
    framing_chars = brief_chars + len(intent) + len(agent.node_id) + len(agent.task_type or "") + len(agent.responsibility)
    embedded, notes, flat = _node_costs(agent, files)
    embedded = min(embedded + sum(dependency_chars), MAX_EMBEDDED_CHARS)

    described, calls = _tool_tokens(agent)
    input_tokens = OVERHEAD_TOKENS + _tokens(framing_chars + embedded + notes) + flat * FLAT_NODE_TOKENS + described
    in_price, out_price = prices
    return agent.model_copy(
        update={
            "estimated_tokens": input_tokens + calls + output,
            "estimated_duration_seconds": input_tokens / INPUT_TOKENS_PER_SECOND
            + output / OUTPUT_TOKENS_PER_SECOND
            + calls / TOOL_CALLS_TOKENS * TOOL_CALLS_SECONDS,
            "estimated_cost_usd": ((input_tokens + calls * TOOL_CALLS_PRICE_SHARE) * in_price + output * out_price) / 1_000_000,
        }
    )


def _dependency_order(agents: list[AgentSpec]) -> list[str]:
    """Agent ids, each after the agents it depends on. A cycle (never in a
    validated plan) is broken where it is found."""
    by_id = {a.node_id: a for a in agents}
    order: list[str] = []
    state: dict[str, int] = {}  # 1 visiting, 2 done
    for root in agents:
        if root.node_id in state:
            continue
        stack: list[tuple[str, int]] = [(root.node_id, 0)]
        state[root.node_id] = 1
        while stack:
            node_id, i = stack.pop()
            deps = by_id[node_id].depends_on
            if i < len(deps):
                stack.append((node_id, i + 1))
                dep = deps[i]
                if dep in by_id and dep not in state:
                    state[dep] = 1
                    stack.append((dep, 0))
            else:
                state[node_id] = 2
                order.append(node_id)
    return order


def longest_path_seconds(agents: Iterable[AgentSpec]) -> float:
    """The run's duration: the longest chain of estimated durations through
    `depends_on`. Dependencies outside `agents` take no time."""
    agents = list(agents)
    by_id = {a.node_id: a for a in agents}
    finish: dict[str, float] = {}
    for node_id in _dependency_order(agents):
        agent = by_id[node_id]
        start = max((finish.get(dep, 0.0) for dep in agent.depends_on), default=0.0)
        finish[node_id] = start + agent.estimated_duration_seconds
    return max(finish.values(), default=0.0)


def with_aggregates(blueprint: DagBlueprint) -> DagBlueprint:
    """The plan with its run-level figures set from its agents' own."""
    agents = blueprint.agents
    return blueprint.model_copy(
        update={
            "aggregate_estimated_tokens": sum(a.estimated_tokens for a in agents),
            "aggregate_estimated_duration_seconds": longest_path_seconds(agents),
            "aggregate_estimated_cost_usd": sum(a.estimated_cost_usd for a in agents),
        }
    )


def _planned_result_chars(planned: DagBlueprint) -> dict[str, int]:
    """How long each agent's result was expected to be, nothing decided
    away."""
    by_id = {a.node_id: a for a in planned.agents}
    chars: dict[str, int] = {}
    for node_id in _dependency_order(planned.agents):
        agent = by_id[node_id]
        given = sum(chars.get(dep, 0) for dep in dict.fromkeys(agent.depends_on))
        chars[node_id] = result_chars(agent, output_tokens(agent, given))
    return chars


def estimate_plan(
    blueprint: DagBlueprint,
    project_root: Path,
    model: str,
    kept_results: Mapping[str, str | None] | None = None,
    planned: DagBlueprint | None = None,
) -> DagBlueprint:
    """Every agent's flight path and estimates, recomputed in dependency
    order, and the plan's aggregates.

    `planned` is the whole plan before Pre-Flight decisions, kept agents
    included. An agent that lost some of its planned context is expected to
    write less, and its dependents count that smaller output.

    `kept_results` are the results of agents kept from an earlier run (not
    in `blueprint`); a dependent counts each at its real length. A kept
    agent with no result counts its output allowance instead."""
    kept = kept_results or {}
    default_prices = prices_for(model)
    files = _Files(project_root)
    by_id = {a.node_id: a for a in blueprint.agents}
    before = {a.node_id: a for a in planned.agents} if planned is not None else {}
    planned_chars = _planned_result_chars(planned) if planned is not None else {}
    estimated: dict[str, AgentSpec] = {}
    # The length of the result each agent passes on.
    outputs: dict[str, int] = {}
    for node_id in _dependency_order(blueprint.agents):
        agent = select_flight_path(by_id[node_id])
        dependency_chars: list[int] = []
        for dep in dict.fromkeys(agent.depends_on):
            if dep in outputs:
                dependency_chars.append(outputs[dep])
            elif (result := kept.get(dep)) is not None:
                dependency_chars.append(len(result))
            elif dep in kept or dep in before:
                # A kept agent whose result is missing: as planned, nothing
                # of its context was decided away.
                dependency_chars.append(planned_chars.get(dep, 0))
        output = output_tokens(agent, sum(dependency_chars))
        if node_id in before:
            output = scaled_output(output, _context_tokens(agent, files), _context_tokens(before[node_id], files))
        outputs[node_id] = result_chars(agent, output)
        # Story 2.4: the spec and story, from the whole plan: an agent also
        # gets the criteria of kept agents.
        brief_chars = len(agent_brief(planned or blueprint, agent) or "")
        agent_prices = prices_for(agent.llm_model) if agent.llm_model else default_prices
        estimated[node_id] = _estimate_agent(
            agent, blueprint.intent, dependency_chars, files, agent_prices, output, brief_chars
        )
    return with_aggregates(blueprint.model_copy(update={"agents": [estimated[a.node_id] for a in blueprint.agents]}))
