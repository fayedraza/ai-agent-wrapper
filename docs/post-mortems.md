# What went wrong, and what we changed

Claude Wrapper was tested by building real projects with it. This page records what failed in those runs, why, and what changed. It is about the app, not about blame: most of these passed every automated test first.

| # | Date | Problem | Found in | Status |
|---|---|---|---|---|
| 1 | Dec 27 | [A finished run left no app behind](#1-a-finished-run-left-no-app-behind) | First teaching-assistant run | Fixed |
| 2 | Dec 29 | [The tests passed, but grading would crash](#2-the-tests-passed-but-grading-would-crash) | [teaching-assistant](https://github.com/fayedraza/teaching-assistant) | Changed; that repo isn't repaired |
| 3 | Dec 29 | [The pushed app couldn't start](#3-the-pushed-app-couldnt-start) | [research-assistant](https://github.com/fayedraza/research-assistant) | Fixed; that repo isn't repaired |
| 4 | Dec 29 | [An agent went ahead without an answer](#4-an-agent-went-ahead-without-an-answer) | [pokemon-cards-scalper-detector](https://github.com/fayedraza/pokemon-cards-scalper-detector) | Fixed |
| 5 | Dec 29 | [The canvas lost its lines during a run](#5-the-canvas-lost-its-lines-during-a-run) | pokemon-cards-scalper-detector | Fixed |
| 6 | Dec 29 | [An estimate was 64 times too low](#6-an-estimate-was-64-times-too-low) | pokemon-cards-scalper-detector | Improved |
| 7 | Dec 30 | [A generated app couldn't be installed](#7-a-generated-app-couldnt-be-installed) | [home-search](https://github.com/fayedraza/home-search) | Changed; not yet tried in a new run |

Dates are when the problem was found, in 2026.

## 1. A finished run left no app behind

- **What happened:** all six agents finished, but there were no new files and nothing on GitHub.
- **Cause:** agents can only read a project and reply with text. The code was in their replies, and the app had no way to turn it into files. The requirements even said it never would.
- **Why it wasn't caught:** the app did what its requirements said. Nobody had tried to get a working project out of it.
- **What changed:** agents give complete files in a fixed form. You review them, the app writes the ones you tick, and it can push them to GitHub ([#35](https://github.com/fayedraza/ai-agent-wrapper/pull/35)).

## 2. The tests passed, but grading would crash

- **What happened:** the first pushed app passed its own tests. Tried with three made-up students, grading stopped with an error.
- **Cause:** the code sent a `temperature` setting that Anthropic's current library no longer accepts, and its default model had been retired a month before. The agents wrote from memory, and that was out of date.
- **Why it wasn't caught:** the generated tests used a stand-in for the AI service, so they never touched the part that broke.
- **What changed:** agents are told which model works today, to keep such names in settings, to test the code that calls outside services, and to end with a list of what to check. The last agent now sees all the others' work and can correct it ([#35](https://github.com/fayedraza/ai-agent-wrapper/pull/35)).

## 3. The pushed app couldn't start

- **What happened:** the code on GitHub stopped at once: `index_store.py` was missing. Older versions of four other files had also been written, which left five tests failing.
- **Cause:** two separate things.
  - The check for secrets took `tokenize=` in that file for a password, and held the file back from the push.
  - When one agent corrected another's file, both versions were listed as equals, with nothing to say which was newer.
- **Why it wasn't caught:** the app did leave the file unticked, but didn't say so where it mattered, next to the push button.
- **What changed:** files left out of a push are named beside the button, that false alarm is gone, and each file is one row with the corrected version ticked and the reason it was replaced ([#36](https://github.com/fayedraza/ai-agent-wrapper/pull/36)).

## 4. An agent went ahead without an answer

- **What happened:** an agent asked for a decision about its draft. The developer asked to see the draft, didn't get it, and the agent then carried on with its own choice.
- **Cause:** two separate things.
  - The agent had written the draft, twice. The app showed only the last 1,200 characters before a question, so it was cut off.
  - Any reply counted as an answer, including "show me first".
- **Why it wasn't caught:** the tests used short questions and clear answers.
- **What changed:** everything written before a question is shown. You can ask for something without deciding, and the app itself then holds the agent until you do decide ([#37](https://github.com/fayedraza/ai-agent-wrapper/pull/37)).

## 5. The canvas lost its lines during a run

- **What happened:** the lines between agents vanished now and then while a run was going.
- **Cause:** each live update made the canvas forget the size of its cards, so for a moment it had nowhere to draw the lines.
- **Why it wasn't caught:** the tests looked at the canvas before and after an update, not during it.
- **What changed:** the cards' sizes and line positions are given up front. A new test counts the lines on every change to the page ([#37](https://github.com/fayedraza/ai-agent-wrapper/pull/37)).

## 6. An estimate was 64 times too low

- **What happened:** a research agent was estimated at about 6,000 tokens and used about 408,000. Other agents were often estimated at twice what they used.
- **Cause:** the estimate left out tool calls, and each one sends the whole conversation again. It also counted every agent's private reasoning as if it were passed on to the next agent.
- **Why it wasn't caught:** the estimate had been checked only against runs from before agents used tools.
- **What changed:** the estimate is now fitted to 19 real runs. On runs left out of the fit, 49 of 61 agents are within 1.5 times the real figure; it was 28 before ([#38](https://github.com/fayedraza/ai-agent-wrapper/pull/38)). The figure for tool calls still rests on only two agents.

## 7. A generated app couldn't be installed

- **What happened:** `npm install` refused the generated `package.json`.
- **Cause:** Claude Wrapper's own instructions, added while fixing problem 2. They tell agents to write version limits like `>=2.6,<3`. Python accepts that; npm needs a space instead of the comma.
- **Why it wasn't caught:** every project pushed until then was in Python.
- **What changed:** agents are told to write version limits the way each package manager reads them, with an example for Python and one for npm. The two version numbers in home-search were corrected by hand.

## What we learned

- **Passing tests don't mean it works.** Tests written with the code share its mistakes. Start the app and use it.
- **A safety check has to be seen.** Holding a file back was reasonable. Doing it quietly broke the app.
- **A request isn't a yes.** If a person has to decide, the app should enforce that, not just ask the agent to wait.
- **Check estimates against real runs,** and again when agents start working differently.
- **A fix can cause the next problem.** Try it on a different kind of project from the one that prompted it.
