# Claude Wrapper

**Describe a task, and a team of Claude agents plans it, works on it and hands you the files, while you approve every step.**

Claude Wrapper is a web app that runs on your own computer. It splits a task between several agents, shows you what each one will read and roughly cost before it starts, lets you watch and steer them, and writes nothing into your project until you say so.

![The run canvas: finished, working and planned agents, with arrows showing who uses whose results](docs/images/readme/canvas.png)

<sub>Screenshots show the real app with a made-up project and figures.</sub>

- [How it works](#how-it-works)
- [Features](#features)
- [Get started](#get-started)
- [Good to know](#good-to-know)
- [Development](#development)

## How it works

### 1. Describe the task and get a plan

Write what you want in plain language. Claude proposes the agents: what each does, whose results it uses, and an estimate of its tokens, time and cost.

![A task and the agents proposed for it, each with an estimate](docs/images/readme/plan.png)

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

**Plan**
- A plan of agents that work side by side where they can, and wait for each other where they must
- Estimates of tokens, time and cost for each agent and the whole run
- A map of the context each agent will draw on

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

**Set up Claude Code**
- Change your project's `.claude/` settings by describing the change, and approve it before it is saved
- See and manage the permissions you have given

## Get started

You need:

- [Node.js](https://nodejs.org) 20.9 or newer
- Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/)
- [Docker](https://www.docker.com), for the local Redis that stores runs
- An [Anthropic API key](https://console.anthropic.com)
- Optional: [GitHub's `gh`](https://cli.github.com), signed in, to create repos and pull requests from the app

```bash
git clone https://github.com/fayedraza/claude-wrapper.git
cd claude-wrapper
cp backend/.env.example backend/.env    # then put your key in backend/.env
scripts/dev.sh
```

Open [http://localhost:3000](http://localhost:3000), choose a project folder, and describe a task. For a first run, pick something small and add "check with me before choosing the design" to see how questions work.

```bash
scripts/dev.sh --status   # what is running
scripts/dev.sh --stop     # stop it
```

Logs are in `.dev/logs/`.

## Good to know

- **Runs cost money.** They use your API key. Small runs have used about 200,000 tokens and large ones over a million. The estimate is a guide, not a limit.
- **Your project's files go to Claude, starting with the plan.** Planning sends your task and the start of the project's text files (up to 4,000 characters each and 60,000 in all) to the Claude API, before you approve anything. Files that usually hold secrets, such as `.env` and keys, are left out by name; a secret inside another file isn't. A run then sends the files you approve.
- **Other services see only what they need.** Tool requests go to the MCP servers you approve, and looking for a server contacts the public MCP Registry. Runs are stored on your computer.
- **Generated code isn't tested for you.** Claude Wrapper doesn't run what the agents write. Install it, run it and read it before you rely on it.
- **It is made for one person on one computer.** There are no accounts, so don't put it on a public server.
- **Signing in to a hosted MCP server in the browser is new** and has had little use with real services.

## Development

| Folder | What is in it |
|---|---|
| `frontend/` | The web app: Next.js 16, React, TypeScript, Tailwind CSS |
| `backend/gateway/` | The API: FastAPI |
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

Neither calls Claude. The browser tests use the app if it is already running on ports 3000 and 8000, and start it if not.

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
