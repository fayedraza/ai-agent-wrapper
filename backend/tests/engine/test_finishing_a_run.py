"""What the first real run with files taught (2026-12-29): the last agent
didn't see all the work, files nobody was asked for were missing, reported
problems stayed, and a connected server was never used."""

from __future__ import annotations

import httpx
import pytest

from dynamic_tools.runtime import ToolActivity, _auth_failure
from engine import agent_call
from engine.agent_call import FINISH_PROMPT, build_user_message
from brain.meta_planner.secret_files import is_template
from engine.apply_files import apply_files, review_files
from engine.mirror import Mirror
from engine.proposed_files import read_files, without_files
from engine.secret_scan import SecretScanner

from .conftest import agent, blueprint
from .test_apply_files import R, _choice, _run as provision
from .test_engine import _run
from .test_proposed_files import block


def _message(project_root, results: dict[str, str], finished: dict[str, str] | None = None) -> str:
    return build_user_message("x", agent("last", depends_on=list(results)), results, project_root, finished=finished)


def test_results_that_fit_are_passed_on_whole(project_root) -> None:
    text = f"Design.\n{block('a.py', 'x = 1')}"
    message = _message(project_root, {"a": text})
    assert text in message and "left out" not in message


def test_files_make_way_before_any_text_is_cut(project_root, monkeypatch) -> None:
    monkeypatch.setattr(agent_call, "MAX_EMBEDDED_CHARS", 3_000)
    big, small = block("big.py", "b" * 4_000), block("small.py", "s = 1")
    results = {"one": f"Plan one.\n{big}\nCheck the port.", "two": f"Plan two.\n{small}\nBug in big.py: fix it."}
    message = _message(project_root, results)
    for kept in ("Plan one.", "Check the port.", "Plan two.", "Bug in big.py: fix it.", "s = 1"):
        assert kept in message
    assert "[file big.py: complete, 1 lines, left out here" in message and "bbbb" not in message
    assert "prompt size limit" not in message and "- big.py (one)" in message


def test_every_agent_is_told_which_files_exist(project_root) -> None:
    finished = {"other": block("b.py", "y"), "cut": "@@file: c.py\n```\nhalf"}
    message = _message(project_root, {"a": block("a.py", "x")}, finished)
    assert "- a.py (a)" in message and "- b.py (other)" in message
    assert "- c.py (cut, incomplete: it was cut off)" in message
    # Only the names: it doesn't depend on that agent.
    assert "### other" not in message
    assert "already proposed" not in _message(project_root, {"a": "No files."})


def test_without_files_keeps_the_text_around_them() -> None:
    text = f"One.\n{block('a.md', '```' + chr(10) + 'x')}\nTwo.\n```\n@@file: example\n```\nThree.\n{block('b.py', 'y')}"
    short = without_files(text)
    assert short.startswith("One.\n[file a.md: complete") and "Two.\n```\n@@file: example\n```\nThree." in short
    assert read_files(short) == []


def test_the_agent_that_combines_the_rest_finishes_the_run(fake_redis, fake_agent_client, project_root) -> None:
    main = agent("main", parent_id=None, depends_on=["w"]).model_copy(update={"task_type": "coordinate"})
    worker = agent("w", parent_id="main").model_copy(update={"task_type": "build"})
    fake_agent_client.behaviors["w"] = lambda _kw: block("a.py", "x = 1")
    _run(blueprint([main, worker]), fake_redis, fake_agent_client, project_root)
    (first,), (last,) = fake_agent_client.calls_for("w"), fake_agent_client.calls_for("main")
    assert FINISH_PROMPT in last["system"] and FINISH_PROMPT not in first["system"]
    assert "- a.py (w)" in last["messages"][0]["content"]
    # Both are told the one model id that surely works, and what it refuses.
    for call in (first, last):
        assert f"`{call['model']}` as the default model id" in call["system"] and "`temperature`" in call["system"]


def test_a_coordinator_that_runs_first_has_nothing_to_finish(fake_redis, fake_agent_client, project_root) -> None:
    main = agent("main", parent_id=None).model_copy(update={"task_type": "coordinate"})
    _run(blueprint([main]), fake_redis, fake_agent_client, project_root)
    assert FINISH_PROMPT not in fake_agent_client.calls[0]["system"]


def test_a_corrected_file_is_the_one_to_use(fake_redis, project_root) -> None:
    provision(fake_redis, project_root, {"w": block("a.py", "1"), "main": block("a.py", "2")})
    plan = blueprint([agent("w", parent_id=None), agent("mid", depends_on=["w"]), agent("main", depends_on=["mid"])])
    Mirror(fake_redis).provision_run(R, "p", plan, "m", None, plan=plan, project_root=str(project_root.resolve()))
    for name, text in (("w", "1"), ("main", "2")):
        Mirror(fake_redis).write_node(R, name, status="completed", result=block("a.py", text))
    Mirror(fake_redis).write_run(R, status="completed")
    old, new = review_files(fake_redis, R, project_root).files
    assert (new.replaces, new.ticked, new.notes) == (["w"], True, [])
    assert (old.replaced_by, old.ticked, old.can_apply) == ("main", False, True)
    # The older one was written: the later one is still offered, ticked.
    apply_files(fake_redis, R, project_root, [_choice(old)])
    old, new = review_files(fake_redis, R, project_root).files
    assert (old.state, new.state, new.ticked, new.notes) == ("same", "changed", True, [])
    # Not over the developer's own change, though.
    (project_root / "a.py").write_text("mine")
    assert not any(f.ticked for f in review_files(fake_redis, R, project_root).files)


TABLE = """
## Corrected

| File | Change |
|---|---|
| `a.py` | A failed download is **retried** now. This made `test_x` fail. |
"""


@pytest.mark.parametrize(
    ("text", "because"),
    [
        (f"@@why: It dropped the last page.\n{block('a.py', '2')}\n{TABLE}", "It dropped the last page."),
        (f"{block('a.py', '2')}\n{TABLE}", "A failed download is retried now. This made test_x fail."),
        (f"{block('a.py', '2')}\n- `b.py`: other\n- `a.py`: G1 is fixed.", "G1 is fixed."),
        (f"{block('a.py', '| `a.py` | not this |')}\nDone.", None),
    ],
)
def test_the_earlier_version_says_why_it_was_replaced(fake_redis, project_root, text, because) -> None:
    plan = blueprint([agent("w", parent_id=None), agent("main", depends_on=["w"])])
    Mirror(fake_redis).provision_run(R, "p", plan, "m", None, plan=plan, project_root=str(project_root.resolve()))
    for name, result in (("w", block("a.py", "1")), ("main", text)):
        Mirror(fake_redis).write_node(R, name, status="completed", result=result)
    Mirror(fake_redis).write_run(R, status="completed")
    old, new = review_files(fake_redis, R, project_root).files
    assert old.replaced_by == "main" and old.replaced_because == new.replaced_because == because
    assert "@@why" not in new.content


def test_a_later_version_that_was_cut_off_replaces_nothing(fake_redis, project_root) -> None:
    plan = blueprint([agent("w", parent_id=None), agent("main", depends_on=["w"])])
    Mirror(fake_redis).provision_run(R, "p", plan, "m", None, plan=plan, project_root=str(project_root.resolve()))
    for name, text in (("w", block("a.py", "1")), ("main", "@@file: a.py\n```\n2")):
        Mirror(fake_redis).write_node(R, name, status="completed", result=text)
    Mirror(fake_redis).write_run(R, status="completed")
    old, cut = review_files(fake_redis, R, project_root).files
    assert (old.replaced_by, old.can_apply, old.ticked, cut.can_apply) == (None, True, False, False)


def test_names_and_words_that_only_look_secret() -> None:
    for text in ("tokenize='porter unicode61'", 'tokenizer = "bert-base1"', "tokenise: 'simple mode1'"):
        scanner = SecretScanner()
        assert scanner.text(text) == text and scanner.findings == []
    scanner = SecretScanner()
    scanner.text("token = 'a1b2c3d4e5'")
    assert scanner.findings
    assert is_template(".env.example") and is_template("config/.env.sample") and not is_template(".env")


def test_python_that_cant_be_parsed_is_flagged(fake_redis, project_root) -> None:
    provision(fake_redis, project_root, {"w": f"{block('bad.py', 'x = 1' + chr(10) + 'def f(:')}\n{block('ok.py', 'x = 1')}"})
    bad, ok = review_files(fake_redis, R, project_root).files
    assert bad.notes == ["It isn't valid Python (line 2), so it won't run."] and not bad.ticked and bad.can_apply
    assert ok.ticked


# --- servers ----------------------------------------------------------------


def test_a_server_that_was_used_isnt_mentioned() -> None:
    from types import SimpleNamespace

    activity = ToolActivity()
    activity.routes = {n: SimpleNamespace(key=(n, "user")) for n in ("used", "idle")}
    activity.calls = [{"server": "used"}]
    activity.note_unused()
    assert activity.problems == ["idle was connected, but the agent didn't use it: its result isn't based on that service"]


@pytest.mark.parametrize(
    ("status", "header", "rejected"),
    [(400, 'Bearer error="invalid_token", error_description="Invalid token"', True), (400, "", False), (401, "", True), (500, "", False)],
)
def test_a_badly_formed_token_counts_as_rejected(status, header, rejected) -> None:
    request = httpx.Request("POST", "https://example.com/mcp")
    response = httpx.Response(status, headers={"www-authenticate": header}, request=request)
    assert _auth_failure(httpx.HTTPStatusError("x", request=request, response=response)) is rejected
