---
title: 'Epic 5: a summary of a finished run (Stories 5.1 to 5.4), readable drafts, steady canvas arrows'
type: 'feature'
created: '2026-12-29'
status: 'done'
baseline_commit: '28599cb'
---

Built directly on the developer's request (2026-12-29): 5.1 marked done, 5.2 to 5.4 and two problems from a real run in one PR.

## What it does

- **Summary panel** on a finished run, next to Review files and Push to GitHub.
  - **5.1:** used against estimated tokens and time per agent and in all, with the difference ("12% over"). Agents that didn't finish are left out of the total. Times aren't added up, because agents work side by side.
  - **5.4:** cancelled tokens on their own line, "0 tokens" when there are none.
  - **5.3:** the files the run wrote, as created or modified against what was there before, what happened to them since, and who wrote and corrected them. `GET /api/runs/{id}/changes` compares with the disk each time. Each file shows lines added and removed, with a total. Files proposed but not written are listed apart, never as changes.
  - **5.2:** Replay, per agent: the context nodes in the order really entered, numbered and drawn that way, with the time, tokens and tool calls of each step.
- **Tokens per step** are recorded as the agent goes (`EnteredNode.tokens_before`, saved run format 7). Runs from before say "tokens not recorded". The steps and what came before the first add up to the agent's total.

## Problems found in a real run

- **A draft was never shown.** An agent wrote a draft twice before its question, but the drawer showed at most 1,200 characters, usually the last paragraphs. The developer asked to see it, got the same again, and the agent went on without an answer.
  - Everything written since the last pause is now shown (up to 20,000 characters), laid out with tables and lists, as plain elements and never as HTML.
  - "Show what it has written" on an agent that paused keeps it readable after the answer, and on one in trouble (`GET /api/runs/{id}/agents/{agent}/written`).
  - An answer that asks for something is not a yes: the agent is told to do it and ask again.
  - **The developer decides, and the app enforces it.** The drawer has two buttons: "Send my decision", and "Ask for this first, I haven't decided" (`decided: false` on the answer). After the second, the question stays open: if the agent finishes without asking again, the app pauses it on the same question, with what it wrote shown, and nothing that depends on it starts. Only a decision, or Stop, ends that.
- **Canvas arrows vanished during a run.** React Flow forgot where arrows meet a card on every update and drew none until it had measured the page again. The run canvas now gives it the cards' size and arrow positions, as the context graph already did for its arrows.

- **Updated files weren't ticked.** Review files ticked only new files, so a run that updated 12 files started with none ticked. An update now starts ticked when its agent read the file as it is on disk; otherwise it stays unticked and says why. Every row shows lines added and removed.

## Verification

`backend/tests/engine/test_run_summary.py`, `tests/e2e/run-summary.spec.ts`, and tests in `question.spec.ts` and `canvas.spec.ts`. The canvas test counts arrows on every change to the page; the old code drops to none.
