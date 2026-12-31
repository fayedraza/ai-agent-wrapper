"""Story 6.1: files read back out of agents' replies."""

from __future__ import annotations

from engine.agent_call import CONTINUE, FILE_CUT, SYSTEM_PROMPT, NodeMarkers, _seeded_fences, join_text, strip_markers
from engine.proposed_files import ProposedFile, guess_files, has_files, read_files

T4 = "````"


def block(path: str, content: str, ticks: str = T4) -> str:
    return f"@@file: {path}\n{ticks}\n{content}\n{ticks}\n@@end-file"


def test_reads_complete_files_exactly() -> None:
    text = f"Here you go.\n\n{block('src/a.py', 'x = 1\n\n  y = 2')}\n\nAnd:\n\n{block('b.txt', 'hi')}\nDone."
    assert read_files(text) == [ProposedFile("src/a.py", "x = 1\n\n  y = 2\n"), ProposedFile("b.txt", "hi\n")]


def test_the_prompt_teaches_the_format_that_is_read() -> None:
    example = SYSTEM_PROMPT[SYSTEM_PROMPT.index("@@file:") : SYSTEM_PROMPT.index("Use a fence of backticks")]
    assert read_files(example) == [
        ProposedFile("path/from/the/project/root.ext", "the complete content of the file\n")
    ]


def test_fences_inside_a_file_dont_end_it_even_when_the_outer_one_is_too_short() -> None:
    readme = "# App\n\n```bash\nmake\n```\n\nThen:\n\n```\nrun\n```\n\nEnd."
    for ticks in ("```", T4):
        assert read_files(block("README.md", readme, ticks)) == [ProposedFile("README.md", readme + "\n")]


def test_the_info_string_backticks_and_dot_slash_are_tolerated() -> None:
    assert read_files("@@file: `./a.py`\n\n```python\nx\n```\n\n@@end-file") == [ProposedFile("a.py", "x\n")]


def test_an_empty_file() -> None:
    assert read_files("@@file: a/__init__.py\n```\n```\n@@end-file") == [ProposedFile("a/__init__.py", "")]


def test_incomplete_files() -> None:
    for text in (
        "@@file: a.py\n```\nx = 1",
        "@@file: a.py\n```\nx = 1\n```",
        "@@file: a.py\n```\nx = 1\n@@end-file",
        "@@file: a.py\nx = 1\n@@end-file",
        "@@file: a.py",
    ):
        (file,) = read_files(text)
        assert (file.path, file.complete) == ("a.py", False), text


def test_a_new_file_before_the_end_line_leaves_the_first_incomplete() -> None:
    files = read_files(f"@@file: a.py\n```\nx = 1\n{block('b.py', 'y')}")
    assert [(f.path, f.complete) for f in files] == [("a.py", False), ("b.py", True)]


def test_the_last_version_of_a_path_wins() -> None:
    assert read_files(f"{block('a.py', 'one')}\n{block('a.py', 'two')}") == [ProposedFile("a.py", "two\n")]


def test_an_example_in_a_code_block_is_not_a_file() -> None:
    assert read_files(f"`````\n{block('a.py', 'x')}\n`````") == []


# --- markers and pauses -----------------------------------------------------


def _markers(text: str, prefix: str = "") -> tuple[list[str], NodeMarkers]:
    seen: list[str] = []
    markers = NodeMarkers({"n1", "n2"}, seen.append, prefix=prefix)
    markers.feed(text + "\n")
    return seen, markers


def test_markers_inside_a_file_are_content_not_signals() -> None:
    content = "```\nopen\n@@question: really?\n@@trouble: no\n@@node: n1"
    text = f"@@node: n2\n{block('doc.md', content)}\nafter"
    seen, markers = _markers(text)
    assert seen == ["n2"] and not markers.paused
    assert read_files(strip_markers(text)) == [ProposedFile("doc.md", content + "\n")]


def test_a_question_after_a_file_with_uneven_fences_still_pauses() -> None:
    _, markers = _markers(f"{block('README.md', '```bash\nmake', '```')}\n@@question: Which one?")
    assert markers.question == "Which one?"


def test_a_forgotten_end_line_doesnt_swallow_a_question() -> None:
    text = "@@file: a.py\n````\nx\n````\n\n@@question: Which?"
    _, markers = _markers(text)
    assert markers.question == "Which?"
    (file,) = read_files(strip_markers(text))
    assert not file.complete


def test_a_file_left_open_when_a_tool_is_used_doesnt_swallow_a_question() -> None:
    seen: list[str] = []
    markers = NodeMarkers({"n1"}, seen.append)
    markers.feed("@@file: a.py\n```\nx = 1\n")
    markers.end_block()
    markers.end_round()
    markers.feed("Hm.\n@@node: n1\n@@question: Which db?\n")
    assert seen == ["n1"] and markers.question == "Which db?"


def test_a_reply_cut_inside_a_file_never_joins_its_halves() -> None:
    kept = "Intro\n\n@@file: a.py\n```\nx = 1\ny ="
    joined = join_text(kept, " 2\n```\n@@end-file\nmore")
    assert FILE_CUT in joined
    assert [(f.path, f.complete) for f in read_files(joined)] == [("a.py", False)]
    # Given again from its start, as CONTINUE asks, it is complete.
    again = join_text(kept, block("a.py", "x = 1\ny = 2"))
    assert read_files(again) == [ProposedFile("a.py", "x = 1\ny = 2\n")]
    assert "@@file:" in CONTINUE


def test_after_a_cut_file_the_next_reply_can_still_ask() -> None:
    kept = "@@file: a.py\n```\nx = 1"
    assert not _seeded_fences(kept).in_file
    _, markers = _markers("Sorry.\n@@question: Which?", prefix=kept)
    assert markers.question == "Which?"


def test_text_without_files_joins_as_before() -> None:
    assert join_text("one\n", "two") == "one\n\ntwo"
    assert join_text("```\none", "two\n```") == "```\none\ntwo\n```"


# --- older runs --------------------------------------------------------------


def test_guesses_the_first_block_under_a_heading_with_one_path() -> None:
    text = (
        "### `pyproject.toml`\n\n```toml\na = 1\n```\n\n```toml\nb = 2\n```\n"
        "### `src/x.py`: the reader\nSome words.\n```python\nx\n```\n"
        "## Step 1: Install\n```bash\nmake\n```\n"
        "### `a.py` and `b.py`\n```python\nz\n```\n"
        "### `config.yaml`\n```bash\ncp a b\n```\n"
        "### `run.sh`\n```bash\necho\n```\n### `Dockerfile`\n```dockerfile\nFROM x\n```\n"
    )
    assert not has_files(text)
    files = guess_files(text)
    assert [(f.path, f.content) for f in files] == [
        ("pyproject.toml", "a = 1\n"), ("src/x.py", "x\n"), ("run.sh", "echo\n"),
        ("Dockerfile", "FROM x\n"),
    ]
    assert all(f.guessed and f.complete for f in files)


def test_a_guess_cut_off_is_incomplete() -> None:
    (file,) = guess_files("### `a.py`\n```python\nx")
    assert file.guessed and not file.complete


def test_the_prompt_shows_version_limits_for_python_and_npm() -> None:
    """npm rejects Python's comma: a generated package.json couldn't be installed."""
    prompt = " ".join(SYSTEM_PROMPT.split())
    assert "Python: `>=2.6,<3`" in prompt
    assert "npm: `>=2.6 <3`" in prompt
