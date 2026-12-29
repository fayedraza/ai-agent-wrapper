"""Read the files an agent proposes out of its reply (Story 6.1).

An agent gives a file as a line `@@file: <path>`, a fence, the complete
content, the closing fence, and a line `@@end-file`. The content ends at a
closing fence followed by the end line, so fences inside a file (a README)
don't cut it short. Anything else is an incomplete file, never a guess.

Replies from before Story 6.1 have no such lines. For those only,
`guess_files` takes the first code block under a heading that names a path.

Pure text: nothing here touches the disk or trusts a path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .agent_call import FILE_CUT, FILE_END, FILE_START, _FENCE, _Fences, closes_fence

_HEADING = re.compile(r"^#{1,6}\s+\S")
_CODE_SPAN = re.compile(r"`([^`]+)`")
# A file name with an extension, or a dotfile, with folders or not.
_PATH = re.compile(r"(?:[\w.@+-]+/)*(?:[\w@+-][\w.@+-]*\.[A-Za-z0-9]{1,10}|\.[A-Za-z][\w.-]*|Dockerfile|Makefile)")
# Blocks that show a command, a change or output rather than a file.
_SHELL = frozenset({"bash", "sh", "shell", "zsh"})
_NOT_A_FILE = _SHELL | {"console", "diff", "patch", "text", "txt"}


def _is_file_block(path: str, language: str) -> bool:
    if language in _SHELL:
        return path.endswith((".sh", ".bash", ".zsh"))
    return language not in _NOT_A_FILE or path.endswith((f".{language}", ".txt"))


@dataclass(frozen=True)
class ProposedFile:
    path: str
    content: str
    complete: bool = True
    guessed: bool = False
    # Why it replaces an earlier version, in the agent's words.
    reason: str | None = None


# Just before a corrected file: why it replaces the earlier version.
_WHY = re.compile(r"^@@why:(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(?:\*\*)?`([^`]+)`(?:\*\*)?\s*[:–—-]+\s*(\S.*)$")
MAX_REASON_CHARS = 400


def _plain(text: str) -> str | None:
    """One line of plain text, without Markdown's marks."""
    text = " ".join(re.sub(r"[`*]+", "", text).split())
    if len(text) > MAX_REASON_CHARS:
        text = f"{text[: MAX_REASON_CHARS - 1].rstrip()}…"
    return text or None


def described_change(text: str, path: str) -> str | None:
    """What a reply says about its change to `path` outside the file itself:
    the rest of a table row, or of a list item, that starts with the path."""
    for line in without_files(text).split("\n"):
        if line.lstrip().startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) > 1 and _clean_path(cells[0]) == path:
                return _plain(" ".join(cells[1:]))
        else:
            item = _BULLET.match(line)
            if item is not None and _clean_path(item.group(1)) == path:
                return _plain(item.group(2))
    return None


def _clean_path(raw: str) -> str:
    path = raw.strip().strip("`").strip()
    return path[2:] if path.startswith("./") else path


def _next_written(lines: list[str], index: int) -> int:
    """The index of the first line from `index` on that isn't blank."""
    while index < len(lines) and not lines[index].strip():
        index += 1
    return index


def _content(lines: list[str]) -> str:
    return "\n".join(lines) + "\n" if lines else ""


def _read_file(path: str, lines: list[str], start: int) -> tuple[ProposedFile, int]:
    """The file whose start line is just before `start`, and where to go on."""
    first = _next_written(lines, start)
    fence = _FENCE.match(lines[first]) if first < len(lines) else None
    body = first + 1 if fence else start
    for i in range(first, len(lines)):
        line = lines[i]
        if line == FILE_CUT or FILE_END.match(line):
            return ProposedFile(path, _content(lines[body:i]), complete=False), i + 1
        if FILE_START.match(line):
            return ProposedFile(path, _content(lines[body:i]), complete=False), i
        if fence and i > first and closes_fence(line, fence.group(1)):
            end = _next_written(lines, i + 1)
            if end < len(lines) and FILE_END.match(lines[end]):
                return ProposedFile(path, _content(lines[body:i])), end + 1
    return ProposedFile(path, _content(lines[body:]), complete=False), len(lines)


def has_files(text: str) -> bool:
    """Whether a reply uses the file format, complete or not."""
    return bool(_read_all(text))


def _read_all(text: str) -> list[ProposedFile]:
    return [file for file, _, _ in _spans(text.split("\n"))]


def without_files(text: str) -> str:
    """A reply with each proposed file replaced by a line naming it."""
    lines = text.split("\n")
    kept: list[str] = []
    done = 0
    for file, start, end in _spans(lines):
        state = "complete" if file.complete else "incomplete"
        count = file.content.count("\n")
        kept += lines[done:start]
        kept.append(f"[file {file.path}: {state}, {count} lines, left out here for space; the developer has it]")
        done = end
    return "\n".join(kept + lines[done:])


def _spans(lines: list[str]) -> list[tuple[ProposedFile, int, int]]:
    """Each file with the lines it takes up, from its start line on."""
    fences = _Fences()
    found: list[tuple[ProposedFile, int, int]] = []
    i = 0
    while i < len(lines):
        start = FILE_START.match(lines[i])
        # Inside an ordinary code block it is only an example.
        if start is not None and not fences.in_code:
            file, end = _read_file(_clean_path(start.group(1)), lines, i + 1)
            last = next((line for line in reversed(lines[:i]) if line.strip()), "")
            why = _WHY.match(last)
            if why is not None:
                file = replace(file, reason=_plain(why.group(1)))
            found.append((file, i, end))
            i = end
            continue
        fences.inside_after(lines[i])
        i += 1
    return found


def read_files(text: str) -> list[ProposedFile]:
    """The files in a reply, in order. A path given twice counts once: the
    last version is the agent's final word."""
    return list({file.path: file for file in _read_all(text)}.values())


def _heading_path(line: str) -> str | None:
    if not _HEADING.match(line):
        return None
    paths = [span for span in _CODE_SPAN.findall(line) if _PATH.fullmatch(span)]
    # A heading about several files doesn't say which one the block is.
    return paths[0] if len(paths) == 1 else None


def guess_files(text: str) -> list[ProposedFile]:
    """Likely files in a reply from before Story 6.1."""
    found: dict[str, ProposedFile] = {}
    lines = text.split("\n")
    path: str | None = None
    i = 0
    while i < len(lines):
        opening = _FENCE.match(lines[i])
        if opening is None:
            if _HEADING.match(lines[i]):
                path = _heading_path(lines[i])
            i += 1
            continue
        end = next((j for j in range(i + 1, len(lines)) if closes_fence(lines[j], opening.group(1))), None)
        language = lines[i][opening.end() :].strip().lower()
        if path is not None:
            if _is_file_block(path, language):
                body = lines[i + 1 : end]
                found[path] = ProposedFile(path, _content(body), complete=end is not None, guessed=True)
            # Only the first block under a heading.
            path = None
        i = len(lines) if end is None else end + 1
    return list(found.values())
