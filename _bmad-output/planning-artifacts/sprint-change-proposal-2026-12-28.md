# Sprint Change Proposal: turn a run into files and push it to GitHub

- **Date:** 2026-12-28
- **Status:** Approved by the developer, 2026-12-28
- **Mode:** Batch
- **Scope:** Moderate (new epic with two stories; no finished work is undone)
- **Builds on:** the planning docs in PR #29, which must merge first

## 1. Issue Summary

After a completed run ("build a teaching assistant"), the developer expected the new app on GitHub. Nothing was pushed, and no app files existed.

1. **Agents only reply with text.** The agent prompt says "you cannot write or edit its files" (`backend/engine/agent_call.py`, `SYSTEM_PROMPT`). Proposed code ends up inside each agent's Markdown result.
2. **Nothing applies those proposals.** No story turns them into files. Story 5.3 (changelog of files created, modified or deleted) assumes files change during a run, so it has nothing to show today.
3. **The app is told never to push.** PRD FR-32: "The app never commits or pushes." Story 3.11: "committing and pushing them is left to me". Spec 1.5b also forbids commits and pushes.

**Evidence from the real runs of 2026-12-27 and 2026-12-28:** most proposed files follow a heading with the path, then a code block, but not reliably. Some headings cover several files, some blocks are only part of a file ("top of `app/reports/render.py`"), and some are commands or sample output. Guessing from Markdown is not safe enough to be the main method.

## 2. Impact Analysis

| Area | Impact |
| --- | --- |
| Epics | New **Epic 6: Apply & Push a Run**, Stories 6.1 and 6.2. Built before Epic 5, whose Story 5.3 depends on 6.1. |
| Epic 3 | Story 3.11's last rule changes: saving still never pushes; pushing is its own confirmed action (6.2). |
| Epic 5 | Story 5.3 lists the files applied through 6.1. |
| PRD | Add FR-33 (apply proposed files) and FR-34 (push to GitHub). Reword FR-32 and the vision's "Git stays in the terminal". |
| Architecture | Add AD-12: agents stay read-only; only the app writes project files, commits or pushes, each after the developer confirms. |
| UX | Two post-run panels: "Review files" and "Push to GitHub". |
| Code | Agent prompt gains a file format; new apply and push modules; new endpoints and two panels. |
| Open PRs | #33 and #34 merge after this, and must be updated on top of it. Conflicts are likely in the agent prompt/call code, `gateway/main.py` and the run view. |

## 3. Recommended Approach

**Direct adjustment:** add one epic. Agents stay read-only, so the approval model is unchanged.

- **Rejected: agents write files directly.** They run in parallel, would need sandboxing and undo, and would write before the developer has seen anything.
- **Rejected: push only the saved reports first** (the 2026-12-20 idea). It would not put the app on GitHub, which is what the developer expected.
- **Risk:** 6.1 medium-high (writes to the developer's project); 6.2 medium (publishes outside the computer).
- **Known limit:** the app does not run or test the generated code. Files from several agents may not fit together, and both panels say so.

## 4. Detailed Change Proposals

### 4.1 New Epic 6: Apply & Push a Run

After a run, review the files the agents propose, write the ones you approve into the project, and push them to GitHub when you confirm. **FRs covered:** FR-33, FR-34.

**Story 6.1: Review proposed files and write the ones I approve**

As a developer, I want to review the files a run proposes and write the ones I approve into my project, so that a run produces an app and not just reports.

- **Given** an agent proposes a file, **then** it gives the complete file between an exact start line naming its path and an exact end line, so nothing is guessed from Markdown.
- **When** the run ends and I open "Review files", **then** I see every proposed file with its agent and whether it is new or changes an existing file, with a diff for changes.
- **And** nothing is written until I confirm, and only the files I ticked are written.
- **Given** two agents propose the same path, **then** I choose one; neither is ticked for me.
- **Given** a file changed on disk since the run read it, or since I opened the review, **then** I am warned and it is not overwritten without a new confirm.
- **And** paths outside the project, through symbolic links, or inside `.git/`, `.claude/` or `claude-wrapper-output/` are refused. Files that look like they hold a secret are flagged and start unticked.
- **And** an incomplete file (the reply was cut off) cannot be ticked.
- **And** if any write fails, files already written by that apply are put back.
- **Given** a run from before this story, **then** files found by heading and code block are offered as "guessed from the report", unticked.

**Story 6.2: Push to a GitHub repo when I confirm**

As a developer, I want to push the applied files to a GitHub repo of my choice, so that the app is on GitHub without leaving Claude Wrapper.

- **Given** I applied files, **when** I open "Push to GitHub", **then** I choose a new repo (private unless I change it) or the project's existing remote, and see the account, repo, branch, commit message and exact file list before confirming.
- **And** it uses my own git and `gh` sign-in. The app never asks for, stores, logs or shows a GitHub credential. Without `gh`, creating a repo is unavailable and the panel says how to set it up.
- **And** only the files listed are committed. Other changes, staged or not, are left as they were. The saved run reports can be added, but start unticked.
- **And** in a repo that already has commits, it pushes a new branch and can open a pull request. It pushes straight to the default branch only for a new, empty repo.
- **And** it never force-pushes, and never pushes without my confirm.
- **And** files are scanned for secrets again right before the commit; a finding blocks the push until I decide.
- **And** if a step fails, I see which steps finished (repo created, committed, pushed) and can retry from there.
- **And** the endpoints in both stories accept only JSON from the app's own page, so another website can't trigger them. (PR #34 adds this protection for the existing endpoints; the two are combined when #34 is updated.)

### 4.2 PRD

- **FR-32** OLD: "The user sees what will be written before it is saved. The app never commits or pushes." NEW: "The user sees what will be written before it is saved. Saving never commits or pushes; pushing is a separate, confirmed action (FR-34)."
- **FR-33 (new):** the user can review the files a run proposes and write the approved ones into the project.
- **FR-34 (new):** the user can commit and push applied files to a new or existing GitHub repo, on explicit confirmation, with their own git setup.
- **Vision:** "Git … stay[s] wherever the developer already runs them" gains "except choosing a project's repo and branch, and pushing a run's files".

### 4.3 Story 3.11

- OLD: "the app only writes the files; committing and pushing them is left to me"
- NEW: "saving only writes the files; it never commits or pushes. Pushing is Story 6.2"

### 4.4 Architecture: AD-12 (new)

Agents never write project files or run git. The app writes, commits and pushes only what the developer confirmed, through one apply module and one push module.

### 4.5 Story 5.3

- ADD: "The files are those written through Story 6.1, compared with what is on disk now."

## 5. Implementation Handoff

- **Scope:** Moderate; implemented by the Developer agent with `bmad-build`, 6.1 then 6.2, in one PR.
- **Order:** #32 → #29 → this PR → #33 → #34.
- **Done when:** the teaching-assistant example is reviewed, written and pushed to its own private GitHub repo from inside the app.
- **Also tested then** (postponed from Story 4.3): an agent calling a real server's tool, a completed browser sign-in, and the fix for GitHub answering 400 to a badly formed token.
