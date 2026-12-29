---
title: 'Story 6.2: Push to a GitHub repo when I confirm'
type: 'feature'
created: '2026-12-29'
status: 'done'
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

## Spec Change Log

- 2026-12-29 (review patches; three reviewers):
  - Retry goes on only if the commit, the remote's address and the GitHub account are the ones confirmed.
  - An unfinished push can be stopped; its commit stays on the branch.
  - A repo made by a failed push is reused only for the same name and visibility.
  - A commit changed by a git hook isn't pushed before the developer has looked.
  - The confirm holds only while the project's branch and latest commit are the ones shown.
  - A new repo for a project with commits gets the current branch first, so its main branch is the project's. The run's files still go on a new branch.
  - A remote with several push addresses is refused; checks look where the push goes, not where a fetch reads.
  - Timed-out git commands are asked to stop first, so no lock files stay behind (`git_ops.run_git`, all callers).
  - `gh`'s sign-in is used only when there is one; `ssh://git@github.com` remotes are recognised.
  - Missing files are listed with the reason, and the commit message is scanned for secrets.

- 2026-12-29 (developer decision after the second real run):
  - Into an existing GitHub repo, "Open a pull request" starts ticked, and goes into the repo's main branch.
  - Files of the run that would stay behind are named next to the push button. `index_store.py` had been held back unnoticed as a possible secret, so the code on GitHub couldn't start.
  - The secret check no longer takes `tokenize=` for a token, nor `.env.example` for a secrets file (its content is still checked).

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

## Suggested Review Order

**Before anything happens**

- Entry point: one push at a time, each step recorded, failures kept.
  [`push_run.py:622`](../../backend/engine/push_run.py#L622)

- Every check made before the first step.
  [`push_run.py:484`](../../backend/engine/push_run.py#L484)

- Retry only with exactly what was confirmed.
  [`push_run.py:585`](../../backend/engine/push_run.py#L585)

**Commit and push**

- Commits exactly the listed files; other staged changes stay.
  [`push_run.py:356`](../../backend/engine/push_run.py#L356)

- Stops before pushing if a hook changed the commit.
  [`push_run.py:436`](../../backend/engine/push_run.py#L436)

- Never forces; a new repo gets the main branch first.
  [`push_run.py:455`](../../backend/engine/push_run.py#L455)

- Uses gh's active account, and only when signed in.
  [`github_cli.py:118`](../../backend/projects/github_cli.py#L118)

**What you see**

- Files, notes and likely secrets.
  [`push_run.py:169`](../../backend/engine/push_run.py#L169)

- The form and the confirm.
  [`PushPanel.tsx:324`](../../frontend/components/run/PushPanel.tsx#L324)

**Supporting**

- A stopped git cleans up its own locks.
  [`git_ops.py:97`](../../backend/projects/git_ops.py#L97)

- Real git, local repos, a fake gh.
  [`test_push_run.py:149`](../../backend/tests/engine/test_push_run.py#L149)
