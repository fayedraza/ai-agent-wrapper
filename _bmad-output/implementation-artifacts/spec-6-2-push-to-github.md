---
title: 'Story 6.2: Push to a GitHub repo when I confirm'
type: 'feature'
created: '2026-12-29'
status: 'in-review'
review_loop_iteration: 0
baseline_commit: '7089d4ce5aba8580af25b5a1c3da54eae261f51b'
context: ['{project-root}/_bmad-output/planning-artifacts/sprint-change-proposal-2026-12-28.md', '{project-root}/_bmad-output/implementation-artifacts/spec-6-1-review-and-write-files.md', '{project-root}/_bmad-output/implementation-artifacts/spec-1-5b-git-actions.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Story 6.1 writes a run's files into the project, but getting them onto GitHub still means leaving the app.

**Approach:** After files are written, a "Push to GitHub" panel shows exactly what will be committed and where it will go. On confirm, the app commits those files and pushes them with the developer's own git and `gh` sign-in.

## Boundaries & Constraints

**Always:**
- Offered once the run has written files (6.1's record). The project must be a git repo; if it isn't, the panel offers 1.5b's "Create a git repo here".
- **Where:** a new GitHub repo (private unless changed; name from the folder, editable), or one of the project's existing remotes.
- **Before confirming, it shows:** the GitHub account and owner, the repo and whether it is private, the branch, the commit message (editable) and every file. If `gh` has several accounts, it shows the active one and how to switch in a terminal.
- **What:** the written files that still exist, ticked. The run's saved report folder can be added, unticked. Files changed since they were written are marked.
- **Only those files are committed.** Other changes, staged or not, stay exactly as they were.
- **Branch:** a repo with no commits commits to its current branch. Otherwise a new branch is created from the current one and switched to (name suggested, editable, must not exist). It pushes to a default branch only when the target repo is new or empty.
- **Pull request:** offered, unticked, when the remote is on GitHub and a new branch was pushed. Never merged.
- **Secrets:** files are scanned when shown and again just before the commit. A finding blocks the push until the developer ticks "Push anyway" for that file.
- Files are committed only if they are still what was shown; otherwise nothing happens and the panel reloads.
- **Steps** (create repo, connect remote, branch, commit, push, pull request) are recorded with the run as they finish. After a failure the panel shows what was done, and Retry goes on from there, never repeating a finished step.
- Pushing to GitHub over https uses `gh`'s sign-in for the account shown, so another stored account can't be used by accident.
- The developer's git hooks and signing run as usual. Nothing waits on a prompt, and every command has a timeout.
- Endpoints use `from_this_app`; messages are scrubbed of credentials.

**Ask First:** a new dependency; any git or `gh` command beyond those the steps need.

**Never:**
- Push without a confirm, force-push, delete a branch or repo, merge, or change an existing remote.
- Ask for, store, log or show a credential, or switch the `gh` account.
- Commit ignored files, `.git`, or anything not listed.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| New private repo | no commits, `gh` signed in | created, committed, pushed; link shown | N/A |
| Existing remote | repo with commits | new branch pushed; PR optional | N/A |
| Other changes | staged and unstaged edits elsewhere | not in the commit; still staged or unstaged | N/A |
| `gh` missing or signed out | — | new repo and PR unavailable, with how to fix; existing remotes still work | N/A |
| Repo name taken | name exists on GitHub | nothing committed | GitHub's message; edit and retry |
| Push rejected | no access, or a hook refuses | commit kept locally; Retry pushes only | git's message |
| Hook fails the commit | pre-commit exits 1 | no commit, nothing pushed | the hook's output |
| No git identity | `user.name` or `user.email` unset | refused before any step | how to set it |
| Secret found | token in a listed file | blocked until "Push anyway" | names file and kind, never the value |
| File changed after shown | hash differs | nothing done, panel reloads | 409 |
| Ignored file | matches `.gitignore` | shown, can't be ticked | N/A |
| Detached HEAD, merge or rebase under way | — | refused | plain message |
| Another run executing here | same project | refused until it ends | plain message |
| Response lost | page reloads mid-push | recorded steps shown; Retry is safe | N/A |

</frozen-after-approval>

## Code Map

- `backend/projects/git_ops.py`: `run_git`, `git_env`, `scrub`, `repo_root`, `create_branch`, `GitError`, `allow_file_urls` (tests push to `file://` bare repos). Its docstring's "No … push … or commit" stays true: the new code goes in its own module.
- `backend/engine/apply_files.py`: `_look`, `_hash`, `path_problem`; `review_files` gives what changed since. `Mirror.read_applied`/`write_applied` (`mirror.py`) are the pattern for the push record.
- `backend/engine/secret_scan.py`: `SecretScanner`. `backend/engine/saved_runs.py`: the saved folder's path.
- `backend/gateway/main.py`: `from_this_app`, `to_this_machine`, `create_files`.
- `frontend/components/run/FilesPanel.tsx`: panel pattern; the new panel sits beside it in `RunStatusList.tsx`. `apiFetch` needs a longer `timeoutMs` here.

## Tasks & Acceptance

**Execution:**
- [x] `backend/engine/push_run.py` (new) -- preview, checks, steps, retry -- the only code that commits or pushes
- [x] `backend/projects/github_cli.py` (new) -- account, create repo, create PR through `gh` -- one place for `gh`, faked in tests
- [x] `backend/engine/models.py`, `mirror.py`, `errors.py` -- push models and record
- [x] `backend/gateway/main.py` -- `GET` and `POST /api/runs/{run_id}/push`
- [x] `frontend/lib/runs-api.ts`, `frontend/components/run/PushPanel.tsx` (new), `RunStatusList.tsx`, `SavePanel.tsx` wording
- [x] `backend/tests/engine/test_push_run.py`, `tests/e2e/push-run.spec.ts` -- every matrix row; real git with local bare repos, a fake `gh`, never GitHub
- [x] planning docs from section 4 of the change proposal (after #29 merges)

**Acceptance Criteria:**
- Given files written from a run in a project with no commits, when I choose a new private repo and confirm, then it holds exactly those files and I get its link.
- Given a push that failed after the commit, when I retry, then there is still one commit and one repo.
- Given a request from another website, when it posts to the push endpoint, then it is refused.

## Design Notes

`git commit --only -- <paths>` leaves other staged changes staged. New files first need `git add -- <paths>`; if the commit fails, only those are unstaged again.

For https GitHub remotes, pass `-c credential.helper= -c credential.helper='!gh auth git-credential'` on the push only; the developer's git config is never changed.

## Verification

**Commands:**
- `cd backend && uv run pytest -q` -- expected: all pass
- `cd backend && uvx ruff check --select F .` -- expected: clean
- `cd frontend && npx tsc --noEmit && npm run lint && npm run build` -- expected: clean
- `npm run test:e2e` -- expected: all pass

**Manual checks:**
- Push the teaching assistant to its own private repo from inside the app.
