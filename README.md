# AI Agent Wrapper

**Describe a task, and a team of AI agents plans it, works on it and hands you the files, while you approve every step.**

AI Agent Wrapper is a local web app that works with **Google Gemini, Anthropic Claude, OpenAI, OpenRouter, Ollama, and any OpenAI-compatible API**. Switch between **Agentic workflow** (splits a task across several agents, shows you what each one will read and roughly cost before it starts, lets you watch and steer them) and **Regular chat** (for quick questions and smaller, targeted updates without full planning overhead) — and nothing is written into your project until you say so.

![The run canvas: finished, working and planned agents, with arrows showing who uses whose results](docs/images/readme/canvas.png)

<sub>Screenshots show the real app with a made-up project and figures.</sub>

- [How it works](#how-it-works)
- [Features](#features)
- [Examples](#examples)
- [How it has progressed](#how-it-has-progressed)
- [Get started](#get-started)
- [Good to know](#good-to-know)
- [Development](#development)

## How it works

### Quick updates: Regular chat

Toggle the workspace to **Regular chat** when you want a quick answer or a small, targeted edit without spinning up a full multi-agent plan. Chat directly with your active model across multiple turns, attach custom project files if needed, and review proposed file diffs side by side before writing or pushing to GitHub.

![Multi-turn Regular chat with the workspace mode toggle, custom file context, and side-by-side proposed diffs](docs/images/readme/chat.png)

### 1. Describe the task and get a plan

For larger work, stay in **Agentic workflow** and write what you want in plain language. Your chosen AI model proposes the agents: what each does, whose results it uses, and an estimate of its tokens, time and cost. You can also attach specific custom files so the planner and Pre-Flight checklist always include them.

![A task and the agents proposed for it, with the Agentic workflow and Regular chat toggle, Plan with BMad switch, and per-agent model selector](docs/images/readme/plan.png)

For a larger task, turn on **Plan with BMad**. The planner first drafts a short spec in the style of the [BMad Method](https://github.com/bmad-code-org/BMAD-METHOD): what the result must do, how you'll know it works, and the questions only you can answer. You edit and approve it, and each agent then gets a story with acceptance criteria. You are warned if no agent covers something in the spec.

### 2. Choose what the agents may use

Every file and MCP server is listed for each agent. Untick anything an agent shouldn't use, and it goes on without it.

![The access checklist, with files and an MCP server ticked per agent](docs/images/readme/approve.png)

### 3. Watch, answer and steer

Follow the run as a list or on the canvas. When an agent needs a decision, it stops and asks. You can decide, or ask to see something first: it can't finish until you have decided.

![An agent's question with three options, and buttons to decide or to ask for something first](docs/images/readme/question.png)

### 4. Review the files

Agents only propose files. You see what is new, what changes and by how many lines, and tick what to write. Then you can push it to GitHub, as a pull request if the repo already exists.

![Proposed files with lines added and removed, and one file's changes open](docs/images/readme/review-files.png)

### 5. See how it went

The summary compares tokens and time with the estimate, and lists the files that changed and who wrote them.

![Used against estimated tokens and time per agent, and the files changed](docs/images/readme/summary.png)

Replay shows the steps one agent really took, with the tokens and tools of each.

![One agent's steps in order, drawn as a route](docs/images/readme/replay.png)

## Features

**Plan & chat**
- Toggle anytime between **Agentic workflow** for multi-step features and **Regular chat** for quick questions and smaller updates
- A plan of agents that work side by side where they can, and wait for each other where they must
- Estimates of tokens, time and cost for each agent and the whole run
- A map of the context each agent will draw on, plus an optional custom-file picker in both modes
- An optional spec to approve first, with a story and acceptance criteria for each agent ("Plan with BMad")

**Stay in control**
- Approve or reject each file and MCP server, per agent
- Answer questions, watch an agent's reasoning, and push on or cancel one that is stuck
- Stop one agent or the whole run, and take back access to a server during a run

**Use tools (MCP)**
- Uses the MCP servers you already set up in Claude Code
- Finds companies' official servers when a task needs one you don't have
- Builds a custom server with FastMCP when there is no official one, and lets you test it before a run

**Keep the result**
- Review, write and push files to a new or existing GitHub repo
- Reopen past runs, and resume an unfinished one from the agents that finished
- Save a run as files in your project, to share through Git

**Make it yours**
- Four color themes, in light or dark: White and gold, Green, Blue and Purple
- The browser tab shows how a run is going: yellow while it works, a question mark when an agent asks you something, green when it is done

**Set up Claude Code**
- Change your project's `.claude/` settings by describing the change, and approve it before it is saved
- See and manage the permissions you have given

## Examples

Each of these was planned, written and pushed to GitHub with AI Agent Wrapper. The code is as the agents wrote it, problems included.

| Project | What was asked for | How it stands |
|---|---|---|
| [pokemon-cards-scalper-detector](https://github.com/fayedraza/pokemon-cards-scalper-detector) | Score how likely each card in a Pokémon set is to be scalped, from a free card API | **Works.** 151 tests pass, and it scores real sets. One agent looked up real cards through an MCP server the app built for it. |
| [home-search](https://github.com/fayedraza/home-search) | A front page for a home search site, checking the design first | **Works.** `npm install` failed until the version numbers in `package.json` were corrected by hand. |
| [home-search, pull request 1](https://github.com/fayedraza/home-search/pull/1) | Add rent search to that page | **Works,** with the same correction. 12 files updated, and all 58 tests pass. |
| [teaching-assistant](https://github.com/fayedraza/teaching-assistant) | Grade student work against a rubric, with a person approving each grade | **Partly.** 145 tests pass, but grading crashes until its model settings are updated. |
| [research-assistant](https://github.com/fayedraza/research-assistant) | Answer questions from a set of papers, with citations | **Doesn't start.** One file, `index_store.py`, was held back from the push. |

## How it has progressed

| When | What the app could do |
|---|---|
| September 2026 | Change Claude Code settings in plain language, manage permissions, and plan a task as a team of agents |
| Mid-December 2026 | Run the plan: live list and canvas, stop, push on, questions, resuming and saving runs |
| Late December 2026 | Use, find and build MCP servers; write files and push them to GitHub; summary and replay |

Then real projects showed what was missing:

- **teaching-assistant** passed its tests, but grading would crash on a retired model. Agents now keep such names in settings, and test the code that calls outside services.
- **research-assistant** reached GitHub without a file it needs, held back by a false alarm nobody noticed. Files left out of a push are now named beside the button.
- **pokemon-cards-scalper-detector** worked as pushed. But an agent went ahead without an answer, and used 64 times its estimate. Agents now wait until you decide, and estimates count tool calls.
- **home-search** worked, but `npm install` failed because of an instruction the app gives its agents. The instruction now covers npm as well as Python.

**[Read the post-mortems](docs/post-mortems.md)** for what happened each time, why it wasn't caught, and what changed.

## Get started

You need:

- [Node.js](https://nodejs.org) 20.9 or newer
- Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/)
- [Docker](https://www.docker.com), for the local Redis that stores runs
- An API key for at least one AI provider (e.g. [Google Gemini](https://aistudio.google.com/apikey), [Anthropic Claude](https://console.anthropic.com), [OpenAI](https://platform.openai.com/api-keys), or [OpenRouter](https://openrouter.ai/keys)) — or a local [Ollama](https://ollama.com) server (no API key needed)
- Optional: [GitHub's `gh`](https://cli.github.com), signed in, to create repos and pull requests from the app

```bash
git clone https://github.com/fayedraza/ai-agent-wrapper.git
cd ai-agent-wrapper
cp backend/.env.example backend/.env    # then add your GEMINI_API_KEY / ANTHROPIC_API_KEY / etc.
scripts/dev.sh
```

Open [http://localhost:3000](http://localhost:3000), choose a project folder, open **Settings** to pick your AI provider and model (e.g. Google Gemini `gemini-2.5-pro`), and describe a task. For a first run, pick something small and add "check with me before choosing the design" to see how questions work.

```bash
scripts/dev.sh --status   # what is running
scripts/dev.sh --stop     # stop it
```

Logs are in `.dev/logs/`.

## Good to know

- **Runs cost money.** They use your API key. Small runs have used about 200,000 tokens and large ones over a million. The estimate is a guide, not a limit.
- **Your project's files go to your configured AI provider, starting with the plan.** Planning (and drafting a spec) sends your task and the start of the project's text files (up to 4,000 characters each and 60,000 in all) to your selected AI provider's API, before you approve anything. Files that usually hold secrets, such as `.env` and keys, are left out by name; a secret inside another file isn't. A run then sends the files you approve.
- **Other services see only what they need.** Tool requests go to the MCP servers you approve, and looking for a server contacts the public MCP Registry. Runs are stored on your computer.
- **Generated code isn't tested for you.** AI Agent Wrapper doesn't run what the agents write, so acceptance criteria are checked by reading, not by running anything. Install it, run it and read it before you rely on it.
- **It is made for one person on one computer.** There are no accounts, so don't put it on a public server.
- **Signing in to a hosted MCP server in the browser is new** and has had little use with real services.

## Development

| Folder | What is in it |
|---|---|
| `frontend/` | The web app: Next.js 16, React, TypeScript, Tailwind CSS |
| `backend/gateway/` | The API: FastAPI |
| `backend/llm/` | Pluggable AI providers: Google Gemini, Anthropic Claude, OpenAI, OpenRouter, Ollama, OpenAI-compatible |
| `backend/brain/` | Planning, estimates, permissions and settings |
| `backend/engine/` | Running agents: LangGraph, live updates, saved runs, files, pushing |
| `backend/dynamic_tools/` | MCP servers: finding, building, signing in |
| `backend/projects/` | Choosing a project, Git and GitHub |
| `tests/` | Browser tests: Playwright |
| `_bmad-output/` | Requirements, architecture, design and a spec per story |

### Run the parts yourself

```bash
docker compose up -d redis

cd backend
uv sync
uv run --env-file .env uvicorn gateway.main:app --reload --timeout-graceful-shutdown 2 --port 8000

# in another terminal
cd frontend
npm install
npm run dev
```

`curl -sf localhost:8000/health` answers `{"status":"ok"}` once the backend is up. Without an API key, planning and settings requests fail with an error in the app.

### Tests

```bash
cd backend && uv run pytest
# from the main folder
npm install && npx playwright install chromium
npm run test:e2e
```

Neither calls an external AI API. The browser tests use the app if it is already running on ports 3000 and 8000, and start it if not.

### Update the screenshots

With the app running: `node scripts/readme-screenshots.mjs`. It answers every backend call with example data, so it reads and changes nothing.

### Signing in to hosted MCP servers (`CLAUDE_WRAPPER_BACKEND_PORT`)

When an agent needs a company's own hosted MCP server that signs you in
(Slack, Notion, ...), the browser comes back to
`http://localhost:<port>/api/oauth/callback`. The port comes from
`CLAUDE_WRAPPER_BACKEND_PORT` (default `8000`), never from the request.
If you run the backend on another port, set it to match, and add that
redirect URL to any app you create for a server that needs your own client
ID. The backend logs the redirect URL at start, and warns when `--port`
differs from it.

```bash
CLAUDE_WRAPPER_BACKEND_PORT=8010 uv run uvicorn gateway.main:app --port 8010
```
