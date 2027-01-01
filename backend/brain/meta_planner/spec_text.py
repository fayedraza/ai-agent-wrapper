"""The approved spec as text (Story 2.4): checking what the developer sends,
and what the planner and each agent are told of it. No Claude call here; the
draft is written in `spec.py`.

`agent_brief` is used both by the engine, which sends it, and by the
estimate, which counts it, so the two can't drift apart."""

from __future__ import annotations

import re

from .models import AgentSpec, DagBlueprint, TaskSpec

# The whole spec, as text. Every agent is sent it, so it has to stay short.
MAX_SPEC_CHARS = 20_000
MAX_CRITERIA = 8
MAX_STORY_CHARS = 1_500
MAX_CRITERION_CHARS = 500

_CAPABILITY_ID = re.compile(r"CAP-[1-9]\d{0,3}")

# Agents that check the work of the agents they depend on.
CHECKING_TYPES = frozenset({"test", "review", "coordinate"})


class SpecNotReadyError(ValueError):
    """The spec can't be planned from yet: something is missing or too long."""


def one_line(text: str) -> str:
    return " ".join(text.split())


def _lines(items: list[str]) -> list[str]:
    return [line for item in items if (line := one_line(item))]


def ready_spec(spec: TaskSpec) -> TaskSpec:
    """The spec the developer approved, tidied: each entry on one line and
    empty ones dropped. Raises `SpecNotReadyError` if it can't be used."""
    capabilities = [
        c.model_copy(update={"id": c.id.strip(), "intent": one_line(c.intent), "success": one_line(c.success)})
        for c in spec.capabilities
        if c.intent.strip() or c.success.strip()
    ]
    if not capabilities:
        raise SpecNotReadyError("The spec needs at least one capability.")
    ids = [c.id for c in capabilities]
    if len(set(ids)) != len(ids) or any(not _CAPABILITY_ID.fullmatch(i) for i in ids):
        raise SpecNotReadyError("Each capability needs an id of its own, such as CAP-1.")
    for capability in capabilities:
        if not capability.intent or not capability.success:
            raise SpecNotReadyError(f"{capability.id} needs both what it does and how to tell that it works.")
    questions = [
        q.model_copy(
            update={"question": one_line(q.question), "answer": "" if q.ask_during_run else one_line(q.answer)}
        )
        for q in spec.questions
        if q.question.strip()
    ]
    if any(not q.answer and not q.ask_during_run for q in questions):
        raise SpecNotReadyError("Answer each open question, or let an agent ask you during the run.")
    ready = TaskSpec(
        why=one_line(spec.why),
        capabilities=capabilities,
        constraints=_lines(spec.constraints),
        non_goals=_lines(spec.non_goals),
        assumptions=_lines(spec.assumptions),
        questions=questions,
    )
    if len(render_spec(ready)) > MAX_SPEC_CHARS:
        raise SpecNotReadyError(f"The spec is too long. Keep it under {MAX_SPEC_CHARS:,} characters.")
    return ready


def render_spec(spec: TaskSpec) -> str:
    parts = [f"Why: {spec.why}"] if spec.why else []
    parts.append(
        "Capabilities:\n" + "\n".join(f"- {c.id}: {c.intent} Success: {c.success}" for c in spec.capabilities)
    )
    decided = [f"{q.question} {q.answer}" for q in spec.questions if not q.ask_during_run]
    for title, items in (
        ("Constraints", spec.constraints),
        ("Not part of this task", spec.non_goals),
        ("Assumptions", spec.assumptions),
        ("Decided by the developer", decided),
        ("Not decided yet", [q.question for q in spec.questions if q.ask_during_run]),
    ):
        if items:
            parts.append(f"{title}:\n" + "\n".join(f"- {item}" for item in items))
    return "\n\n".join(parts)


def _criteria(agent: AgentSpec) -> str:
    return "\n".join(f"- {criterion}" for criterion in agent.acceptance_criteria)


def agent_brief(plan: DagBlueprint, agent: AgentSpec) -> str | None:
    """What an agent of a plan made from a spec is told besides its
    responsibility; None for any other plan. An agent that checks others'
    work also gets their acceptance criteria."""
    if plan.spec is None:
        return None
    parts = [f"The spec the developer approved for the whole task:\n\n{render_spec(plan.spec)}"]
    if any(q.ask_during_run for q in plan.spec.questions):
        parts.append(
            "Ask the developer about something under \"Not decided yet\" only if your responsibility or story "
            "gives you that question. Otherwise use what the agents you depend on report, and say so if it is missing."
        )
    if agent.story:
        parts.append(f"Your story:\n{agent.story}")
    if agent.covers:
        parts.append(f"Capabilities you deliver: {', '.join(agent.covers)}")
    if agent.acceptance_criteria:
        parts.append(
            f"Your work is done when:\n{_criteria(agent)}\n"
            "Before you finish, compare your result with each of these, and name any it doesn't meet."
        )
    if agent.task_type in CHECKING_TYPES:
        by_id = {a.node_id: a for a in plan.agents}
        checked = [by_id[d] for d in dict.fromkeys(agent.depends_on) if d in by_id and by_id[d].acceptance_criteria]
        if checked:
            listed = "\n\n".join(f"{a.node_id}:\n{_criteria(a)}" for a in checked)
            parts.append(
                f"Acceptance criteria of the agents whose work you are given:\n\n{listed}\n\n"
                "Check their work against these by reading it, and name each one that isn't met. "
                "Nothing has been run, so never say that a criterion passed a test."
            )
    return "\n\n".join(parts)


def with_stories(agents: list[AgentSpec], spec: TaskSpec | None) -> tuple[list[AgentSpec], list[str]]:
    """The agents with their stories tidied, and the ids of the spec's
    capabilities none of them covers. Without a spec, no agent has a story."""
    if spec is None:
        return [a.model_copy(update={"story": "", "acceptance_criteria": [], "covers": []}) for a in agents], []
    known = [c.id for c in spec.capabilities]
    tidied = [
        a.model_copy(
            update={
                "story": one_line(a.story)[:MAX_STORY_CHARS],
                "acceptance_criteria": [c[:MAX_CRITERION_CHARS] for c in _lines(a.acceptance_criteria)][:MAX_CRITERIA],
                "covers": [i for i in known if i in {c.strip().upper() for c in a.covers}],
            }
        )
        for a in agents
    ]
    covered = {i for a in tidied for i in a.covers}
    return tidied, [i for i in known if i not in covered]
