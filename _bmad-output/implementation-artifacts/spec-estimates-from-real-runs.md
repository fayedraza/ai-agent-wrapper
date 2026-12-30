---
title: 'Estimates fitted to 19 real runs, tool calls included'
type: 'bugfix'
created: '2026-12-30'
status: 'done'
baseline_commit: 'e7e7c28'
---

Requested by the developer on 2026-12-30. Changes the figures and part of the formula of `spec-estimate-accuracy.md`; its other rules stand: deterministic, no Claude call, nothing learned from history while running.

## What was wrong

- **Reasoning was counted as passed on.** An agent's whole output counted as input for every agent after it. Only its result is sent, about half as much.
- **Builders were set too high** (28,000 tokens; the typical one writes 21,000).
- **Tool calls were left out.** Each call sends the conversation again: 9 calls used 182k tokens, 22 used 400k, both estimated at about 6k.
- **Reading was assumed three times too slow**, so later agents' times were too long.

## The formula now

- Input: 1,200 + characters / 2.5 + 50 per node without a file + what the agent is given. A dependency counts at its result's length: output x characters per output token, by task type.
- Output: an allowance by task type. Testers and the agent that finishes the run write in proportion to the results they are given (0.28 and 0.14 tokens a character).
- MCP servers: the tools' descriptions for any agent given them (12,000 tokens when not known yet). A research agent is also charged 280,000 tokens for calls, once however many servers it has, at half the input price because most of it is read from the cache.
- Time: input / 6,500 + output / 125 tokens a second, + 25 s for tool calls.

## How well it does

61 agents in 8 runs since 2026-12-28, when agents got their current instructions:

| | Before | Now | Now, on runs left out of the fit |
|---|---|---|---|
| Within 1.5x on tokens | 28 | 50 | 49 |
| Typical miss | 1.53x | 1.19x | 1.23x |
| Worst miss | 64x | 2.8x | 3.2x |

Completed runs: 0.78x to 1.61x of the actual total (before: 0.74x to 2.41x).

## Limits

- Tool calls rest on two recorded agents. Runs from before 2026-12-28 with a server that was never called come out up to 2x too high.
- Small additions to an existing project come out high (1.6x on the one recorded): a builder is assumed to be typical.
- Answering an agent's questions sends its conversation again. That isn't predicted.
- All runs used Opus 5.5.

## Test data

`recorded_runs.json` now holds shapes and figures only. The repository is public, and the earlier file had the tasks' and agents' text.
