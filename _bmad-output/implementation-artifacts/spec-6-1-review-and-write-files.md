---
title: 'Story 6.1: Review proposed files and write the ones I approve'
type: 'feature'
created: '2026-12-28'
status: 'done'
review_loop_iteration: 0
baseline_commit: 'efb25fa92f6ee0c5f9c4c111c876ca7fdda261e6'
context: ['{project-root}/_bmad-output/planning-artifacts/sprint-change-proposal-2026-12-28.md', '{project-root}/_bmad-output/implementation-artifacts/spec-1-5b-git-actions.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A finished run leaves its proposed code inside each agent's text. Nothing turns it into files, so a run never produces an app.

**Approach:** Agents give complete files in an exact format inside their reply. After the run, a "Review files" panel lists them; the app writes only the ones the developer ticks and confirms.

## Boundaries & Constraints

**Always:**
- Agents stay read-only. Files are read from the stored reply at review time; the reply is the only source.
- Format, each on its own line: `@@file: <path>`, a fence, the complete content, the closing fence, `@@end-file`. The end is a closing fence followed directly by `@@end-file`, so code fences inside a file (a README) can't cut it short.
- Review is offered once a run has ended, whatever its outcome, when it proposes at least one file.
- Each file shows its path, agent, "new" or "changes an existing file", and its content, or a diff for changes.
- Starts ticked: a complete file, new or an update by an agent that read the file as it is now, with no warning (updates since 2026-12-29, on the developer's request). Everything else starts unticked with its reason.
- Applying sends the path, agent, and hashes of the content reviewed and of the file on disk. If either differs now, nothing is written and the review reloads.
- All or nothing: a failed write puts back every file already written, and removes folders it created.
- What was written (path, agent, hashes, time) is stored with the run in Redis, for Stories 6.2 and 5.3.
- Writing goes to the run's own project, never whichever project is open now.
- Both panel and result say: the app doesn't run or test this code, and files from different agents may not fit together.
- The apply endpoint accepts only JSON from this app's page (same check as PR #34).

**Ask First:** a new dependency; deleting or renaming project files; any git command.

**Never:**
- Write without a confirm, or write a file that wasn't shown.
- Write outside the project, through a symbolic link, or to `.git`, `.claude`, `claude-wrapper-output` or `.mcp.json` (any letter case).
- Run, install, format or test the written code. Commit or push (Story 6.2).

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| New file | one agent, complete | ticked; written on confirm, folders created | N/A |
| Existing file | the agent read it, unchanged since | diff with lines added and removed, ticked; keeps its permissions | N/A |
| Existing file | the agent didn't read it | diff, warning, unticked | N/A |
| Two agents, one path | both complete | a choice between them, none picked | apply refuses two for one path |
| Same agent repeats a path | two complete versions | the last one is used | N/A |
| Cut off | no end line, or the agent paused inside the file | "incomplete", can't be ticked | N/A |
| Changed since the run | the agent read it; hash differs | warning, unticked | N/A |
| Agent didn't see all of it | never read, or over the prompt limit | warning that content may be lost, unticked | N/A |
| Changed during review | hash differs on apply | nothing written, review reloads | 409, plain message |
| Unsafe path | absolute, `..`, link, `.git/…` | shown as refused, can't be ticked | 400 if sent anyway |
| Paths that clash | `App.py` + `app.py`, or `a` + `a/b` | can't be applied together | 400, names both |
| Likely secret | content or a name like `.env` | flagged, unticked | N/A |
| Hidden secret | saved run with "[hidden: …]" in the file | "a secret was hidden", can't be ticked | N/A |
| Identical | same as on disk | "already in the project", nothing to tick | N/A |
| Write fails | disk full, no permission | earlier writes put back | plain message; says so if a file couldn't be put back |
| Older run | heading with a path, then a code block | "guessed from the report", unticked | N/A |

</frozen-after-approval>

## Code Map

- `backend/engine/agent_call.py`
  - `SYSTEM_PROMPT` :108 says "proposed changes (for example as diffs)"; replace with the file format.
  - `_Fences` :182, used by `strip_markers` :239 and `NodeMarkers` :259: treat everything from `@@file:` to `@@end-file` as inside a block, so an inner fence can't hide a later `@@question:`.
  - `join_text` :1219 adds a line break where a paused reply resumes, which would corrupt a file cut there: insert `@@file-cut` when the kept text ends inside a file. `CONTINUE` :668 asks for such a file again from its start.
  - `fingerprint` :579 (hash of a project file); `_read_file` :516 cuts at `MAX_FILE_CHARS` (`brain/meta_planner/prompt_limits.py`).
- `backend/engine/saved_runs.py`: `_write_files` :471 (staged write, then replace) and `_check_no_link` :199 are the patterns to follow. `OUTPUT_DIR_NAME` :53.
- `backend/engine/secret_scan.py`: `SecretScanner`, and its "[hidden: looks like a …]" text. `brain/meta_planner/secret_files.py`: `is_secret_path`.
- `backend/engine/mirror.py`: `run_key` :71, `read_run` :561. `RunAgentView.file_fingerprints` (`models.py` :273) is what the agent read.
- `backend/gateway/main.py`: `read_save`/`create_save` :1047-1061 show `open_run` and `run_project`. Copy `from_this_app`, `RequestRefusedError` and `_LOCAL_HOST` unchanged from `origin/feat/epic-4-story-4-2-revoke-mid-run`, so updating #34 is simple.
- `frontend/components/run/SavePanel.tsx` (panel pattern), `RunStatusList.tsx` :728 (where it goes), `frontend/lib/runs-api.ts` :287.
- Tests: `backend/tests/engine/test_saved_runs.py`, `tests/e2e/save-run.spec.ts`, `tests/support/live-run.ts`.

## Tasks & Acceptance

**Execution:**
- [x] `backend/engine/agent_call.py` -- file format in the prompt, fence tracking, cut line -- agents give files that can be read back exactly
- [x] `backend/engine/proposed_files.py` (new) -- read files from replies, including the guess for older runs -- pure, no disk access
- [x] `backend/engine/apply_files.py` (new) -- path checks, review (state, diff, warnings), apply with put-back, record -- the only code that writes project files
- [x] `backend/engine/models.py`, `mirror.py` -- review/apply models; applied files stored with the run
- [x] `backend/gateway/main.py` -- `GET` and `POST /api/runs/{run_id}/files`, with `from_this_app` on the POST
- [x] `frontend/lib/runs-api.ts`, `frontend/components/run/FilesPanel.tsx` (new), `RunStatusList.tsx` -- the panel
- [x] `backend/tests/engine/test_proposed_files.py`, `test_apply_files.py`, `test_agent_call`-level marker tests, `tests/e2e/review-files.spec.ts` -- every matrix row

**Acceptance Criteria:**
- Given a finished run with proposed files, when I tick some and confirm, then exactly those are in the project and the panel lists them.
- Given a file holding code fences and `@@question:` text, when it is read back, then its content is unchanged and the agent didn't pause.
- Given I reopen the run later, when I open the panel, then it shows what was written before and what has changed since.
- Given a request from another website, when it posts to the apply endpoint, then it is refused.

## Spec Change Log

- 2026-12-28 (review patches; three reviewers):
  - A question after a file left open by a tool call, or after a forgotten end line, was dropped. Both now pause the agent.
  - Undo keeps the replaced file beside the new one until the end, so a full disk can't stop it, and never overwrites an edit made meanwhile.
  - Paths are checked again before folders are made; a lost answer from Redis leaves no false record; the answer after a write no longer depends on Redis.
  - More warnings: read-only files, line endings, files that tools run by themselves in any folder, agents given more than fits in one prompt.
  - Results a resumed run kept from an older run are still guessed.
  - The panel reads the files again after any failed write, keeps ticks that still apply, and is locked while writing.
  - Reading the review is refused for a Host that isn't this machine, because diffs show project files.
  - Deferred: a crash in the middle of writing, and keeping the written-files list in saved runs.

- 2026-12-29 (after the first real run: a teaching assistant, 8 agents, 31 files, pushed to GitHub):
  - **The last agent couldn't see all the work.** It needed 222,000 characters and the limit was 120,000. The limit is now 400,000. Past it, whole files are left out by name, and no result is cut in the middle.
  - **Four modules were nobody's job**, though the design named them. Every agent now gets the list of files already proposed, the agent that combines the results writes what is missing, and the planner must give every part an owner.
  - **The review agent's findings reached nobody.** The combining agent now corrects them. Its version of a file is marked as the later one in Review files; the developer still chooses.
  - **The app crashed at its first use** although its 145 tests passed: a retired model, and a setting the installed library no longer has. Agents are told which model id works today, to bound dependency versions, and to test the code that calls outside services.
  - **GitHub's MCP server was connected and never used.** Agents are told to look facts up with read-only tools, and a run now says when a connected server wasn't used.
  - Review files flags Python that can't be parsed. The app still never runs the code.
  - A malformed GitHub token (answered with 400) now asks again, as a refused one does.

- 2026-12-29 (developer decision after the second real run, a research assistant; changes the "two agents, one path" row above):
  - **One row per file.** When one agent had seen all the other versions, its version is the one to use and starts ticked; the earlier ones are kept under "Use an earlier version instead". Only agents that worked side by side still leave a choice. In that run the older versions of 4 corrected files were picked, which left 5 tests failing; with the later ones 135 of 136 pass.
  - The earlier version says why it was replaced, in the correcting agent's words: a `@@why:` line before its file, or else what its report says about that file.
  - A file as this same run wrote it can be updated without a warning.
  - A pop-up says when a watched run ends, and leads to reviewing, saving and pushing.

## Design Notes

A closing fence counts only when the next line is `@@end-file`. A new `@@file:` before that marks the earlier file incomplete.

`difflib` is slow on large inputs: above 5,000 lines on either side, show both sizes and the full new content instead of a diff.

## Verification

**Commands:**
- `cd backend && uv run pytest -q` -- expected: all pass (Redis up)
- `cd backend && uvx ruff check --select F .` -- expected: clean
- `cd frontend && npx tsc --noEmit && npm run lint && npm run build` -- expected: clean
- `npm run test:e2e` -- expected: all pass

**Manual checks:**
- Run the teaching-assistant task again in a throwaway folder, write its files, and compare them with the panel.

## Suggested Review Order

**Writing to your project**

- Entry point: re-checks what you reviewed, writes all or nothing, records it.
  [`apply_files.py:482`](../../backend/engine/apply_files.py#L482)

- Checks each path again just before replacing it.
  [`apply_files.py:415`](../../backend/engine/apply_files.py#L415)

- Undo never overwrites an edit made meanwhile.
  [`apply_files.py:429`](../../backend/engine/apply_files.py#L429)

- Which paths are refused, judged as text.
  [`apply_files.py:77`](../../backend/engine/apply_files.py#L77)

- Walks the path one folder at a time and never follows links.
  [`apply_files.py:96`](../../backend/engine/apply_files.py#L96)

**What agents write**

- The file format agents are told to use.
  [`agent_call.py:120`](../../backend/engine/agent_call.py#L120)

- Keeps text inside a file from counting as a question or marker.
  [`agent_call.py:217`](../../backend/engine/agent_call.py#L217)

- Reads files back; anything without a clear end is incomplete.
  [`proposed_files.py:60`](../../backend/engine/proposed_files.py#L60)

- Guesses for older runs only.
  [`proposed_files.py:114`](../../backend/engine/proposed_files.py#L114)

**Review**

- Warnings, and what starts ticked.
  [`apply_files.py:200`](../../backend/engine/apply_files.py#L200)

- Two versions of one file, and clashing paths.
  [`apply_files.py:276`](../../backend/engine/apply_files.py#L276)

- The panel: tick, confirm, write.
  [`FilesPanel.tsx:119`](../../frontend/components/run/FilesPanel.tsx#L119)

**Supporting**

- Only this app's page may write.
  [`main.py:1056`](../../backend/gateway/main.py#L1056)

- The record Stories 6.2 and 5.3 will read.
  [`mirror.py:432`](../../backend/engine/mirror.py#L432)

- One test or more per row of the table.
  [`test_apply_files.py:64`](../../backend/tests/engine/test_apply_files.py#L64)
