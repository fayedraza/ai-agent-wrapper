import type { Page, Route } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';

// Story 2.4: the "Plan with BMad" switch. The spec, the plan and the
// checklist are intercepted with page.route() -- no real Claude call is made.

const SKIP_NETWORK_MONITORING = { annotation: [{ type: 'skipNetworkMonitoring' }] };
const TASK = 'Describe the task you want to get done';
const APPROVE = 'Approve spec and plan agents';

const draft = {
  why: 'Readers want to read at night.',
  capabilities: [
    { id: 'CAP-1', intent: 'A reader can turn on dark mode.', success: 'The page turns dark.' },
    { id: 'CAP-2', intent: 'The choice is kept.', success: 'It is still dark after a reload.' },
  ],
  constraints: ['No new packages'],
  non_goals: ['Other themes'],
  assumptions: [],
  questions: [
    { question: 'Where should the switch go?', answer: '', ask_during_run: false },
    { question: 'Which shade of dark?', answer: '', ask_during_run: false },
  ],
};

function plan(spec: unknown) {
  const agent = {
    node_id: 'ui-worker',
    parent_id: null,
    responsibility: 'Build the switch',
    depends_on: [],
    nodes: [],
    flight_path: [],
    estimated_tokens: 1000,
    estimated_duration_seconds: 4,
    estimated_cost_usd: 0.002,
    story: spec ? 'Readers get a switch in the header.' : '',
    acceptance_criteria: spec ? ['Given a page, when it is switched, then it turns dark.'] : [],
    covers: spec ? ['CAP-1'] : [],
  };
  return {
    plan_id: 'plan-1',
    intent: 'add dark mode',
    agents: [agent],
    aggregate_estimated_tokens: 1000,
    aggregate_estimated_duration_seconds: 4,
    aggregate_estimated_cost_usd: 0.002,
    spec: spec ?? null,
    uncovered_capabilities: spec ? ['CAP-2'] : [],
  };
}

const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

interface Calls {
  drafts: unknown[];
  plans: { intent: string; spec?: typeof draft }[];
}

/** Answers every call; the first `failures` plans fail. */
async function openPage(page: Page, failures = 0): Promise<Calls> {
  const calls: Calls = { drafts: [], plans: [] };
  await page.route('**/api/meta-planner/spec', (route: Route) => {
    calls.drafts.push(route.request().postDataJSON());
    return route.fulfill(json(draft));
  });
  await page.route('**/api/meta-planner/decompose', (route: Route) => {
    const body = route.request().postDataJSON();
    calls.plans.push(body);
    return calls.plans.length <= failures
      ? route.fulfill({ ...json({ error_code: 'meta_planner.llm_error', message: 'Claude is busy', node_id: null }), status: 502 })
      : route.fulfill(json(plan(body.spec)));
  });
  await page.route('**/api/preflight/checklist', (route: Route) =>
    route.fulfill(json({ agents: [{ agent_id: 'ui-worker', items: [] }] })),
  );
  await page.goto('/');
  await page.getByLabel(TASK).fill('add dark mode');
  return calls;
}

async function draftTheSpec(page: Page) {
  await page.getByRole('switch', { name: 'Plan with BMad' }).click();
  await page.getByRole('button', { name: 'Draft the spec' }).click();
  await expect(page.getByRole('heading', { name: 'Review the spec' })).toBeVisible();
}

async function answerQuestions(page: Page) {
  await page.getByLabel('Where should the switch go?').fill('In the header');
  await page.getByTestId('spec-question').nth(1).getByRole('checkbox').check();
}

test.describe('Plan with BMad', () => {
  test('[P0] a spec is approved, then its agents show their stories', async ({ page }) => {
    const calls = await openPage(page);
    await draftTheSpec(page);
    const approve = page.getByRole('button', { name: APPROVE });

    await expect(page.getByText('2 questions are still open', { exact: false })).toBeVisible();
    await expect(approve).toBeDisabled();
    await answerQuestions(page);
    await page.getByRole('group', { name: 'CAP-1' }).getByLabel('It works when').fill('Every page turns dark.');
    await approve.click();

    await expect(page.getByText('Covers CAP-1')).toBeVisible();
    await expect(page.getByTestId('uncovered-capabilities')).toContainText('CAP-2: The choice is kept.');
    await expect(page.getByText('Spec approved: 2 capabilities')).toBeVisible();
    await page.getByText('Build the switch').click();
    await expect(page.getByText('Readers get a switch in the header.')).toBeVisible();
    await expect(page.getByRole('list', { name: 'Acceptance criteria of ui-worker' })).toContainText('it turns dark');

    expect(calls.drafts).toEqual([{ intent: 'add dark mode' }]);
    expect(calls.plans).toHaveLength(1);
    expect(calls.plans[0].spec?.capabilities[0].success).toBe('Every page turns dark.');
    expect(calls.plans[0].spec?.questions).toEqual([
      { question: 'Where should the switch go?', answer: 'In the header', ask_during_run: false },
      { question: 'Which shade of dark?', answer: '', ask_during_run: true },
    ]);

    await page.getByRole('button', { name: 'Review access', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Review access before this run starts' })).toBeVisible();
  });

  test('[P0] with the switch off, a task is planned as before', async ({ page }) => {
    const calls = await openPage(page);

    await expect(page.getByRole('switch', { name: 'Plan with BMad' })).not.toBeChecked();
    await page.getByRole('button', { name: 'Decompose task' }).click();

    await expect(page.getByText('Build the switch')).toBeVisible();
    await expect(page.getByTestId('spec-review')).toBeHidden();
    expect(calls.drafts).toEqual([]);
    expect(calls.plans).toEqual([{ intent: 'add dark mode' }]);
  });

  test('[P1] a failed plan keeps the edited spec', SKIP_NETWORK_MONITORING, async ({ page }) => {
    const calls = await openPage(page, 1);
    await draftTheSpec(page);
    await answerQuestions(page);

    await page.getByRole('button', { name: APPROVE }).click();
    await expect(page.getByText('Claude is busy')).toBeVisible();
    await expect(page.getByLabel('Where should the switch go?')).toHaveValue('In the header');

    await page.getByRole('button', { name: APPROVE }).click();
    await expect(page.getByText('Covers CAP-1')).toBeVisible();
    expect(calls.plans).toHaveLength(2);
    expect(calls.drafts).toHaveLength(1);
  });

  test('[P1] changing the task or the spec drops what no longer fits', async ({ page }) => {
    await openPage(page);
    await draftTheSpec(page);

    await page.getByLabel(TASK).fill('add a light mode');
    await expect(page.getByText('The task has changed since its spec was drafted', { exact: false })).toBeVisible();
    await expect(page.getByTestId('spec-review')).toBeHidden();

    await page.getByLabel(TASK).fill('add dark mode');
    await answerQuestions(page);
    await page.getByRole('button', { name: APPROVE }).click();
    await expect(page.getByText('Build the switch')).toBeVisible();
    await page.getByRole('button', { name: 'Open the spec' }).click();
    await page.getByRole('button', { name: 'Remove CAP-1' }).click();
    await expect(page.getByText('Build the switch')).toBeHidden();
    await page.getByRole('button', { name: 'Add a capability' }).click();
    await expect(page.getByRole('group', { name: 'CAP-3' })).toBeVisible();
    await expect(page.getByRole('button', { name: APPROVE })).toBeEnabled();
    await page.getByRole('group', { name: 'CAP-3' }).getByLabel('What it does').fill('Something');
    await expect(page.getByRole('button', { name: APPROVE })).toBeDisabled();
  });

  test('[P1] the switch is remembered', async ({ page }) => {
    await openPage(page);
    await page.getByRole('switch', { name: 'Plan with BMad' }).click();
    await page.reload();
    await expect(page.getByRole('switch', { name: 'Plan with BMad' })).toBeChecked();
    await expect(page.getByRole('button', { name: 'Draft the spec' })).toBeVisible();
  });
});
