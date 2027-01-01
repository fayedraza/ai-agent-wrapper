// Takes the README's screenshots: the real app, showing a made-up project.
// Every backend call is answered here, so nothing is read, run or changed.
//
//   scripts/dev.sh && node scripts/readme-screenshots.mjs
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from '@playwright/test';

const BASE_URL = process.env.BASE_URL ?? 'http://localhost:3000';
const OUT = path.join(path.dirname(fileURLToPath(import.meta.url)), '../docs/images/readme');
const START = Date.parse('2026-12-30T10:00:00Z');
const at = (seconds) => new Date(START + seconds * 1000).toISOString();

const PROJECT = '/home/you/recipe-box';
const INTENT = 'Add recipe search to my recipe box: by ingredient and cooking time. Check with me before choosing the layout';

const node = (node_id, topic, source = 'claude_context', source_ref = null, more = {}) => ({
  node_id, topic, source, source_ref, neighbors: [], required: true, status: null, telemetry: null, live_stream: null, checkpoint_ref: null, ...more,
});
const linked = (nodes) => nodes.map((n, i) => ({ ...n, neighbors: nodes[i + 1] ? [nodes[i + 1].node_id] : [] }));
const GITHUB = {
  name: 'github', scope: 'user', uses_credentials: true,
  tools: [
    { name: 'search_issues', description: 'Search issues', can_make_changes: false },
    { name: 'get_file_contents', description: 'Read a file', can_make_changes: false },
  ],
};

// id, type, what it does, depends on, context, [tokens, seconds, dollars], [input, output, start, end]
const AGENTS = [
  ['issue-researcher', 'research', 'Finds what people asked for in the project\'s GitHub issues about search.', [],
    linked([node('requests', 'Search requests in issues', 'mcp', 'github', { mcp_server: GITHUB }), node('data', 'Recipe data shape', 'codebase_file', 'data/recipes.json')]),
    [61_000, 60, 0.21], [52_400, 3_900, 0, 48]],
  ['search-planner', 'plan', 'Proposes the search layout, checks it with you, then specifies the pieces to build.', ['issue-researcher'],
    linked([node('page', 'Current recipe page', 'codebase_file', 'src/pages/recipes.tsx'), node('layouts', 'Layout options'), node('filters', 'Filter rules')]),
    [13_500, 70, 0.18], [10_800, 7_200, 50, 118]],
  ['search-builder', 'build', 'Builds the ingredient and cooking-time filters.', ['search-planner'],
    linked([node('data', 'Recipe data shape', 'codebase_file', 'data/recipes.json'), node('rules', 'Filter rules'), node('api', 'Search function')]),
    [30_000, 170, 0.45], [9_100, 19_600, 120, 274]],
  ['page-builder', 'build', 'Adds the search bar and results to the recipe page.', ['search-planner'],
    linked([node('page', 'Current recipe page', 'codebase_file', 'src/pages/recipes.tsx'), node('layout', 'Chosen layout')]),
    [25_000, 150, 0.36], [9_700, 21_300, 120, 291]],
  ['search-tester', 'test', 'Writes tests for the filters and the page.', ['search-builder', 'page-builder'],
    linked([node('cases', 'Edge cases'), node('tooling', 'Test setup', 'codebase_file', 'package.json')]),
    [58_000, 190, 0.60], [28_300, 16_900, 293, 432]],
  ['main-orchestrator', 'coordinate', 'Combines the results, fills gaps and corrects problems the others found.', ['search-builder', 'page-builder', 'search-tester'],
    linked([node('goal', 'What you asked for'), node('results', 'Every agent\'s result')]),
    [40_000, 70, 0.27], [39_500, 9_800, 434, 521]],
].map(([id, task_type, responsibility, depends_on, nodes, estimate, actual]) => ({ id, task_type, responsibility, depends_on, nodes, estimate, actual }));

const sum = (i) => AGENTS.reduce((total, a) => total + a.estimate[i], 0);
const plan = {
  plan_id: 'demo', intent: INTENT,
  agents: AGENTS.map((a) => ({
    node_id: a.id, parent_id: a.id === 'main-orchestrator' ? null : 'main-orchestrator', responsibility: a.responsibility, task_type: a.task_type,
    depends_on: a.depends_on, nodes: a.nodes, flight_path: a.nodes.map((n) => n.node_id),
    estimated_tokens: a.estimate[0], estimated_duration_seconds: a.estimate[1], estimated_cost_usd: a.estimate[2],
  })),
  aggregate_estimated_tokens: sum(0), aggregate_estimated_duration_seconds: 60 + 70 + 170 + 190 + 70, aggregate_estimated_cost_usd: sum(2),
};

const item = (agent_id, n) => ({
  agent_id, node_id: n.node_id, kind: n.source === 'mcp' ? 'mcp' : 'file', target: n.source_ref, sensitive: false, outside_project: false, unnamed: false,
  required: true, saved_grant: false, pre_approved: true,
  ...(n.source === 'mcp'
    ? { configured_server: true, source_label: 'existing: your server', scope: 'user', status: 'available', tools: GITHUB.tools, uses_credentials: true }
    : {}),
});
const checklist = {
  agents: AGENTS.map((a) => ({ agent_id: a.id, items: a.nodes.filter((n) => n.source_ref).map((n) => item(a.id, n)) })),
};

/** The run as it is `now` seconds in. */
function runAt(now, more = {}) {
  const finished = now >= 521;
  return {
    run_id: 'demo', plan_id: 'demo', intent: INTENT, model: 'claude-opus-5-5', model_source: null, status: finished ? 'completed' : 'executing',
    created_at: at(0), finished_at: finished ? at(521) : null, can_resume: false, project_root: PROJECT,
    agents: AGENTS.map((a) => {
      const [input, output, start, end] = a.actual;
      const done = now >= end;
      const going = !done && now >= start;
      const part = going ? (now - start) / (end - start) : 1;
      const step = (end - start) / (a.nodes.length + 1);
      const entered = a.nodes
        .map((n, i) => ({ node_id: n.node_id, at: at(start + 4 + step * i), tokens_before: Math.round((input * 0.7 + output * 0.2) + (i * (input * 0.3 + output * 0.6)) / a.nodes.length) }))
        .filter((n) => Date.parse(n.at) <= START + now * 1000);
      return {
        agent_id: a.id, responsibility: a.responsibility, task_type: a.task_type, depends_on: a.depends_on, nodes: a.nodes, flight_path: a.nodes.map((n) => n.node_id),
        status: done ? 'completed' : going ? 'executing' : null, result: done ? RESULTS[a.id] : null, error: null,
        input_tokens: done || going ? input : null, output_tokens: done || going ? Math.round(output * part) : null, tokens_estimated: going,
        started_at: done || going ? at(start) : null, finished_at: done ? at(end) : null, pauses: [],
        entered_nodes: entered, current_node: going ? (entered.at(-1)?.node_id ?? null) : null, thinking_available: true, thinking: null,
        tool_calls: a.id === 'issue-researcher' && done ? ['search_issues', 'search_issues', 'get_file_contents'].map((tool, i) => ({
          server: 'github', tool, can_make_changes: false, input_summary: '{}', outcome: 'ok', result_summary: '', duration_seconds: 0.8, at: at(6 + i * 5),
        })) : [],
        estimated_tokens: a.estimate[0], estimated_duration_seconds: a.estimate[1],
        ...(more[a.id] ?? {}),
      };
    }),
  };
}

const RESULTS = {
  'issue-researcher': 'Four open issues ask for search. Most want to search by what is in the fridge.',
  'search-planner': 'Layout B: a search bar with filter chips above the recipe grid.',
  'search-builder': 'Filters by any number of ingredients and by a maximum cooking time.',
  'page-builder': 'The recipe page has a search bar, filter chips and a results count.',
  'search-tester': '14 tests: filters alone, together, and with no matches.',
  'main-orchestrator': 'Search is complete. One fix: ingredients now match in the singular and plural.\n\n@@file: src/lib/search.ts\n```\nx\n```\n@@end-file',
};

const QUESTION = {
  status: 'waiting_input', question: 'Which search layout do you want?',
  question_context: [
    'Your recipe page is a plain grid. The layout decides where the search goes and what the page looks like on a phone.', '',
    '| Layout | How it looks | Good for |', '|---|---|---|',
    '| **A. Sidebar** | Filters down the left side | Many filters at once |',
    '| **B. Bar and chips** | One search bar, filter chips below it | Phones, quick searches |',
    '| **C. Step by step** | Pick ingredients first, then time | First-time visitors |', '',
    '**My recommendation:** B. It suits two filters and works best on a phone.',
  ].join('\n'),
  thinking: 'Two filters only, and most of the issues mention phones, so a sidebar is more than this needs. But the look of the page is their choice, not mine.',
  current_node: 'layouts',
};

const DIFF = [
  '--- a/src/pages/recipes.tsx', '+++ b/src/pages/recipes.tsx', '@@ -1,7 +1,15 @@',
  ' import recipes from "../../data/recipes.json";', '+import { useState } from "react";', '+import SearchBar from "../components/SearchBar";', '+import { searchRecipes } from "../lib/search";', ' ',
  ' export default function Recipes() {', '+  const [query, setQuery] = useState({ ingredients: [], maxMinutes: null });', '+  const found = searchRecipes(recipes, query);', '   return (', '-    <Grid recipes={recipes} />',
  '+    <>', '+      <SearchBar query={query} onChange={setQuery} count={found.length} />', '+      <Grid recipes={found} />', '+    </>', '   );', ' }',
].join('\n');
const file = (name, agent_id, added, removed, more = {}) => ({
  path: name, agent_id, state: removed ? 'changed' : 'new', guessed: false, can_apply: true, ticked: true, notes: [], also_from: [], replaces: [], replaced_by: null, replaced_because: null,
  content: '', diff: removed ? DIFF : null, added, removed, content_hash: name, disk_hash: removed ? 'd' : null, ...more,
});
const FILES = [
  file('src/pages/recipes.tsx', 'page-builder', 9, 1),
  file('src/components/SearchBar.tsx', 'page-builder', 74, 0),
  file('src/lib/search.ts', 'main-orchestrator', 41, 0, { replaces: ['search-builder'], also_from: [{ agent_id: 'search-builder', path: 'src/lib/search.ts' }] }),
  file('tests/search.test.ts', 'search-tester', 118, 0),
  file('README.md', 'main-orchestrator', 9, 2),
];
const CHANGES = {
  project_root: PROJECT, pending: [],
  changes: FILES.map((f) => ({ path: f.path, operation: f.removed ? 'modified' : 'created', now: 'unchanged', contributors: [f.agent_id, ...f.replaces], added: f.added, removed: f.removed })),
};

const PROVIDERS = {
  active_provider: 'gemini',
  active_model: 'gemini-2.5-pro',
  active_base_url: null,
  model_source: 'settings',
  providers: [
    {
      id: 'gemini', label: 'Google Gemini', env_var: 'GEMINI_API_KEY', alt_env_vars: ['GOOGLE_API_KEY'],
      configured: true, key_source: 'env', key_hint: 'AIza...9x2Q', requires_api_key: true,
      default_model: 'gemini-2.5-pro', default_base_url: null, supports_base_url: false,
      suggested_models: [{ id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro' }, { id: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash' }],
    },
    {
      id: 'anthropic', label: 'Anthropic Claude', env_var: 'ANTHROPIC_API_KEY', alt_env_vars: [],
      configured: true, key_source: 'env', key_hint: 'sk-a...4f1K', requires_api_key: true,
      default_model: 'claude-sonnet-4-5', default_base_url: null, supports_base_url: false,
      suggested_models: [{ id: 'claude-sonnet-4-5', label: 'Claude Sonnet 4.5' }],
    },
  ],
};

const PROJECT_FILES = {
  project_root: PROJECT,
  files: ['data/recipes.json', 'src/pages/recipes.tsx', 'src/components/SearchBar.tsx', 'src/lib/search.ts', 'tests/search.test.ts', 'README.md'],
  omitted: 0,
};

const CHAT_SEARCHBAR_DIFF = [
  '--- a/src/components/SearchBar.tsx',
  '+++ b/src/components/SearchBar.tsx',
  '@@ -18,6 +18,16 @@ export default function SearchBar({ query, onChange, count }: Props) {',
  '   const quickActive = query.maxMinutes === 30;',
  '   return (',
  '     <div className="flex flex-wrap items-center gap-2">',
  '+      <button',
  '+        type="button"',
  '+        aria-pressed={quickActive}',
  '+        onClick={() => onChange({ ...query, maxMinutes: quickActive ? null : 30 })}',
  '+        className={quickActive ? "chip chip-active" : "chip"}',
  '+      >',
  '+        Under 30 min',
  '+      </button>',
  '       <span className="text-sm text-muted">{count} recipes</span>',
  '     </div>',
].join('\n');

const CHAT_TEST_DIFF = [
  '--- a/tests/search.test.ts',
  '+++ b/tests/search.test.ts',
  '@@ -42,3 +42,10 @@ describe("searchRecipes", () => {',
  '   it("returns all recipes when query is empty", () => {',
  '     expect(searchRecipes(recipes, { ingredients: [], maxMinutes: null })).toHaveLength(recipes.length);',
  '   });',
  '+  it("filters recipes under 30 minutes when quick chip is active", () => {',
  '+    const found = searchRecipes(recipes, { ingredients: [], maxMinutes: 30 });',
  '+    expect(found.every((r) => r.minutes <= 30)).toBe(true);',
  '+  });',
  ' });',
].join('\n');

const CHAT_PROPOSED_FILES = [
  file('src/components/SearchBar.tsx', 'chat', 8, 0, { state: 'changed', diff: CHAT_SEARCHBAR_DIFF, disk_hash: 'sb1' }),
  file('tests/search.test.ts', 'chat', 4, 0, { state: 'changed', diff: CHAT_TEST_DIFF, disk_hash: 'ts1' }),
];

const CHAT_TURNS = [
  {
    prompt: 'How does the recipe page currently filter cooking time, and where should a quick "Under 30 min" chip live?',
    display: 'Right now `src/pages/recipes.tsx` passes `query.maxMinutes` into `searchRecipes`, controlled only by a numeric input in `src/components/SearchBar.tsx`.\n\nThe cleanest place for an **Under 30 min** toggle chip is right beside the recipe count in `src/components/SearchBar.tsx`, toggling `maxMinutes` between `30` and `null`.',
    files: [],
  },
  {
    prompt: 'Great — add that "Under 30 min" toggle chip to SearchBar.tsx and a unit test for it.',
    display: 'Added the **Under 30 min** toggle chip to `src/components/SearchBar.tsx` (with `aria-pressed` state) and added a unit test in `tests/search.test.ts` covering the 30-minute cap.',
    files: CHAT_PROPOSED_FILES,
  },
];

const browser = await chromium.launch();
mkdirSync(OUT, { recursive: true });

/** A page showing the run as `run`, its clock stopped at `now` seconds. */
async function open(url, { now = 0, run = null, height = 900 } = {}) {
  const context = await browser.newContext({ viewport: { width: 1200, height }, deviceScaleFactor: 2, colorScheme: 'light', reducedMotion: 'reduce' });
  const page = await context.newPage();
  await page.clock.setFixedTime(START + now * 1000);
  const answers = {
    '/api/projects/current': { project: { path: PROJECT, name: 'recipe-box', branch: 'main', repo_root: PROJECT }, locked: false, problem: null, suggestion: null },
    '/api/projects/files': PROJECT_FILES,
    '/api/llm/providers': PROVIDERS,
    '/api/meta-planner/decompose': plan,
    '/api/preflight/checklist': checklist,
    '/api/runs/demo': run,
    '/api/runs/demo/files': { project_root: PROJECT, files: FILES, applied: [] },
    '/api/runs/demo/changes': CHANGES,
    '/api/runs/demo/keep-offers': { offers: [] },
  };
  await page.route(/\/api\//, (route) => {
    const answer = answers[new URL(route.request().url()).pathname];
    // Nothing ever reaches the real backend.
    return answer ? route.fulfill({ json: answer }) : route.fulfill({ status: 404, json: { error_code: 'demo', message: 'Not in the demo.' } });
  });
  // The live updates and chat streams stay mocked so nothing hits the real backend.
  await page.addInitScript(({ shown, chatTurns }) => {
    const real = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith('/api/chat/stream')) {
        const body = init?.body ? JSON.parse(String(init.body)) : { messages: [] };
        const userCount = (body.messages || []).filter((m) => m.role === 'user').length;
        const turn = chatTurns[Math.min(Math.max(userCount - 1, 0), chatTurns.length - 1)];
        const events = [
          { type: 'meta', provider: 'gemini', model: 'gemini-2.5-pro', custom_files: body.custom_files || [] },
          { type: 'delta', text: turn.display },
          { type: 'done', full_text: turn.display, display_text: turn.display, files: turn.files, new_top_level_dirs: [], input_tokens: 1840, output_tokens: 320 },
        ];
        const sse = events.map((ev) => `data: ${JSON.stringify(ev)}\n\n`).join('');
        return new Response(new ReadableStream({
          start(controller) {
            controller.enqueue(new TextEncoder().encode(sse));
            controller.close();
          },
        }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
      if (!url.endsWith('/events')) return real(input, init);
      return new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(`event: run\ndata: ${JSON.stringify(shown)}\n\n`));
          if (shown.status !== 'executing') controller.close();
        },
      }), { status: 200 });
    };
  }, { shown: run, chatTurns: CHAT_TURNS });
  await page.goto(BASE_URL + url);
  // The Next.js development badge isn't part of the app.
  await page.addStyleTag({ content: 'nextjs-portal { display: none }' });
  return page;
}

async function shoot(name, target) {
  await target.page?.().waitForTimeout(400);
  await target.screenshot({ path: path.join(OUT, `${name}.png`), animations: 'disabled' });
  console.log(name);
}

async function planned() {
  const page = await open('/', { height: 1180 });
  await page.getByLabel('Describe the task you want to get done').fill(INTENT);
  await page.getByRole('button', { name: 'Decompose task' }).click();
  await page.getByText('Aggregate estimate:').waitFor();
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, 'plan.png') });
  console.log('plan');
  await page.getByRole('button', { name: 'Review access', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Approve & Run' }).waitFor();
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, 'approve.png') });
  console.log('approve');
}

async function chat() {
  const page = await open('/', { height: 910 });
  await page.getByRole('button', { name: 'Regular chat', exact: true }).click();
  const input = page.getByLabel('Message your AI model');
  const send = page.getByRole('button', { name: 'Send', exact: true });

  await input.fill(CHAT_TURNS[0].prompt);
  await send.click();
  await page.getByTestId('chat-message-assistant').first().waitFor();

  await input.fill(CHAT_TURNS[1].prompt);
  await send.click();
  await page.getByTestId('chat-message-assistant').nth(1).waitFor();

  const filesPanel = page.getByTestId('chat-files-panel');
  await filesPanel.getByText('src/components/SearchBar.tsx', { exact: true }).waitFor();
  await filesPanel.getByText('Show diff', { exact: true }).first().click();
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, 'chat.png') });
  console.log('chat');
}

async function canvas() {
  const page = await open('/?run=demo&view=canvas', { now: 205, run: runAt(205), height: 1900 });
  await page.getByTestId('card-search-builder').waitFor();
  await page.getByTestId('card-main-orchestrator').waitFor();
  await page.waitForTimeout(800);
  await shoot('canvas', page.locator('.run-canvas'));
}

async function question() {
  const page = await open('/?run=demo', { now: 84, run: runAt(84, { 'search-planner': QUESTION }), height: 1250 });
  const button = page.getByRole('button', { name: 'Answer the question from search-planner' });
  if (!(await page.getByTestId('trouble-drawer').isVisible().catch(() => false))) await button.click({ timeout: 5000 }).catch(() => {});
  await page.getByLabel('Your answer').fill('Show me B on a phone first');
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, 'question.png') });
}

async function results() {
  const page = await open('/?run=demo', { now: 530, run: runAt(530), height: 1000 });
  await page.getByRole('button', { name: 'Review files', exact: true }).first().click();
  const files = page.getByRole('region', { name: 'Review files' });
  await files.getByText('Show changes').first().click();
  await shoot('review-files', files);
  await page.getByRole('button', { name: 'Close files' }).click();
  await page.getByRole('button', { name: 'Summary', exact: true }).click();
  const summary = page.getByRole('region', { name: 'Summary', exact: true });
  await summary.getByRole('list', { name: 'Files changed' }).waitFor();
  await shoot('summary', summary);
  await page.getByRole('button', { name: 'Replay issue-researcher' }).click();
  const replay = page.getByRole('dialog', { name: 'Replay: issue-researcher' });
  await replay.getByTestId('replay-step').first().waitFor();
  await page.setViewportSize({ width: 1200, height: 900 });
  await shoot('replay', replay);
}

const failed = (await Promise.allSettled([planned(), chat(), canvas(), question(), results()])).filter((r) => r.status === 'rejected');
await browser.close();
for (const { reason } of failed) console.error(reason);
process.exit(failed.length ? 1 : 0);
