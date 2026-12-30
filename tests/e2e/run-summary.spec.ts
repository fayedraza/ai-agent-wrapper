import type { Page, Route } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';
import { difference, replayOf, toolNames } from '../../frontend/lib/run-summary';
import type { RunAgentView } from '../../frontend/lib/runs-api';

// Epic 5: how a finished run went. All mocked.

const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
const at = (second: number) => new Date(Date.parse('2026-12-29T10:00:00Z') + second * 1000).toISOString();
const node = (node_id: string, topic: string) => ({
  node_id, topic, source: 'claude_context', source_ref: null, neighbors: [], required: true, status: null, telemetry: null, live_stream: null, checkpoint_ref: null,
});
const call = (tool: string, second: number, outcome = 'ok') => ({
  server: 's', tool, can_make_changes: false, input_summary: '{}', outcome, result_summary: '', duration_seconds: 1, at: at(second),
});
const agent = (agent_id: string, more: Record<string, unknown> = {}) => ({
  agent_id, responsibility: `${agent_id} work`, depends_on: [], nodes: [], flight_path: [], status: 'completed', result: 'Done', error: null,
  input_tokens: 1000, output_tokens: 200, started_at: at(0), finished_at: at(60), estimated_tokens: 1000, estimated_duration_seconds: 60, ...more,
});
const builder = agent('builder', {
  nodes: [node('a', 'Auth'), node('b', 'Billing'), node('c', 'Cache')], flight_path: ['a', 'b'],
  entered_nodes: [
    { node_id: 'b', at: at(5), tokens_before: 300 }, { node_id: 'a', at: at(20), tokens_before: 500 }, { node_id: 'c', at: at(40), tokens_before: 900 },
  ],
  tool_calls: [call('search', 6), call('fetch', 41, 'error')],
});
const run = (agents: unknown[], status = 'completed') => ({
  run_id: 'r1', plan_id: 'p', intent: 'a shop', model: 'm', model_source: null, status, created_at: at(0), finished_at: at(90), can_resume: false, agents,
});

async function openSummary(page: Page, shown: unknown, changes: unknown[] = [], pending: unknown[] = []) {
  await page.route('**/api/runs/r1/events', (route: Route) =>
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: `event: run\ndata: ${JSON.stringify(shown)}\n\n` }),
  );
  await page.route('**/api/runs/r1/changes', (route: Route) => route.fulfill(json({ project_root: '/work/shop', changes, pending })));
  await page.goto('/?run=r1');
  await page.getByRole('button', { name: 'Summary', exact: true }).click();
  return page.getByRole('region', { name: 'Summary', exact: true });
}

test.describe('Summary figures', () => {
  test('[P0] differences and a replay add up', () => {
    expect([difference(1120, 1000), difference(920, 1000), difference(1002, 1000), difference(5, null), difference(null, 5), difference(5, 0), difference(64_000, 1000)]).toEqual(
      ['12% over', '8% under', 'as estimated', null, null, null, '64 times the estimate'],
    );
    const replay = replayOf(builder as unknown as RunAgentView);
    expect(replay.steps.map((s) => [s.nodeId, s.tokens, s.calls.map((c) => c.tool)])).toEqual([['b', 200, ['search']], ['a', 400, []], ['c', 300, ['fetch']]]);
    expect(replay.before! + replay.steps.reduce((sum, s) => sum + s.tokens!, 0)).toBe(replay.total);
    expect(toolNames([call('a', 1), call('b', 2), call('a', 3), call('a', 4, 'error')] as never)).toBe('a ×2, b, a (error)');
    // From before tokens were recorded per step.
    const old = replayOf({ ...builder, entered_nodes: [{ node_id: 'a', at: at(1) }] } as unknown as RunAgentView);
    expect(old.steps[0].tokens).toBeNull();
  });
});

test.describe('Run summary', () => {
  test('[P0] estimate against actual, per agent and in all, with no cancelled work said as zero', async ({ page }) => {
    const panel = await openSummary(page, run([builder, agent('tester', { input_tokens: 700, output_tokens: 100, finished_at: at(30) })]));
    await expect(panel.getByTestId('summary-builder')).toContainText('1.2k / 1k20% over');
    await expect(panel.getByTestId('summary-builder')).toContainText('1m 0s / 1m 0sas estimated');
    await expect(panel.getByTestId('summary-tester')).toContainText('800 / 1k20% under');
    await expect(panel.getByTestId('summary-tester')).toContainText('30s / 1m 0s50% under');
    await expect(panel.getByTestId('summary-total')).toContainText('All agents2k / 2kas estimated');
    await expect(panel.getByTestId('summary-cancelled')).toHaveText('Cancelled work: 0 tokens');
    await expect(panel.getByText('No files were written from this run.', { exact: false })).toBeVisible();
  });

  test('[P0] cancelled work is a line of its own, never in the totals', async ({ page }) => {
    const stopped = agent('stopped', { status: 'cancelled', result: null, input_tokens: null, output_tokens: null, cancelled_input_tokens: 5000, cancelled_output_tokens: 40 });
    const panel = await openSummary(page, run([builder, stopped], 'cancelled'));
    await expect(panel.getByTestId('summary-cancelled')).toHaveText('Cancelled work: at least 5,040 tokens, not included above');
    await expect(panel.getByTestId('summary-total')).toContainText('Finished agents1.2k / 1k20% over');
  });

  test('[P0] the files the run changed, by whom, as they are on disk now', async ({ page }) => {
    const panel = await openSummary(page, run([builder]), [
      { path: 'a.py', operation: 'created', now: 'unchanged', contributors: ['main', 'builder'] },
      { path: 'old.txt', operation: 'modified', now: 'changed', contributors: ['builder'] },
      { path: 'gone.py', operation: 'created', now: 'missing', contributors: ['builder'] },
    ]);
    await expect(panel.getByRole('list', { name: 'Files changed' }).getByRole('listitem')).toHaveText([
      'a.py Created · by main, correcting builder', 'old.txt Modified, then changed again · by builder', 'gone.py Created, then deleted · by builder',
    ]);
  });

  test('[P0] changed files show lines added and removed, and what is not written yet is apart', async ({ page }) => {
    const panel = await openSummary(page, run([builder]), [
      { path: 'a.py', operation: 'modified', now: 'unchanged', contributors: ['builder'], added: 12, removed: 3 },
      { path: 'b.py', operation: 'created', now: 'unchanged', contributors: ['builder'], added: 5, removed: 0 },
    ], [{ path: 'c.py', agent_id: 'builder', operation: 'modify', added: 7, removed: 1 }]);
    const changed = panel.getByRole('list', { name: 'Files changed' }).getByRole('listitem');
    await expect(changed.nth(0)).toContainText('+12 −3');
    await expect(changed.nth(1)).toContainText('+5 −0');
    await expect(panel.getByText('2 files')).toContainText('+17 −3');
    const pending = panel.getByRole('list', { name: 'Proposed, not written yet' }).getByRole('listitem');
    await expect(pending).toHaveCount(1);
    await expect(pending).toContainText('+7 −1');
    await expect(pending).toContainText('Changes an existing file · from builder');
  });

  test('[P0] a replay shows the route really taken, with tokens and tools per step', async ({ page }) => {
    const panel = await openSummary(page, run([builder, agent('quiet')]));
    await expect(panel.getByTestId('summary-quiet')).toContainText('not reported');
    const button = panel.getByRole('button', { name: 'Replay builder' });
    await button.click();
    const dialog = page.getByRole('dialog', { name: 'Replay: builder' });
    await expect(dialog.getByText('Replay: what happened, not live')).toBeVisible();
    const steps = dialog.getByTestId('replay-step');
    await expect(steps).toHaveCount(3);
    await expect(steps.nth(0)).toContainText('Billingafter 5s · about 200 tokens · planned as stop 2Tools: search');
    await expect(steps.nth(1)).toContainText('Authafter 20s · about 400 tokens · planned as stop 1');
    await expect(steps.nth(2)).toContainText('not on the planned pathTools: fetch (error)');
    await expect(dialog.getByTestId('replay-total')).toContainText('300 tokens before the first step');
    // Drawn in the order taken, not planned.
    await expect(dialog.locator('[data-drawn-id="b"]')).toContainText('Route stop 1');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(button).toBeFocused();
  });
});
