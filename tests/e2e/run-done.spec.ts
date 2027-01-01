import type { Page } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';
import { json, startRun, view } from '../support/live-run';

// The pop-up that says a watched run has ended and what to do next. All mocked.

const DONE = { main: 'completed', 'api-worker': 'completed', 'docs-worker': 'completed' } as const;
const FILES = '@@file: a.py\n```\nx\n```\n@@end-file';
const popup = (page: Page) => page.getByTestId('run-done');

test.describe('A run that ends while it is watched', () => {
  test('[P0] pops up, and leads to the files', async ({ page }) => {
    await page.route('**/api/runs/run-1/files', (route) =>
      route.fulfill(json({ project_root: '/work/shop', files: [], applied: [] })),
    );
    const live = await startRun(page, view({ main: 'executing' }, 'executing'));
    await expect(popup(page)).toHaveCount(0);

    await live.send(view(DONE, 'completed', { main: { result: FILES } }), { end: true });
    await expect(popup(page)).toContainText('Your run is done');
    await expect(popup(page)).toContainText('All 3 agents finished.');
    await expect(popup(page)).toContainText('push to GitHub');

    await popup(page).getByRole('button', { name: 'Review the files' }).click();
    await expect(popup(page)).toHaveCount(0);
    const panel = page.getByRole('region', { name: 'Review files' });
    await expect(panel).toBeVisible();
    await expect(panel).toBeFocused();
  });

  test('[P0] without files it offers saving, and says when agents did not finish', async ({ page }) => {
    await page.route('**/api/runs/run-1/save', (route) =>
      route.fulfill(json({ folder: 'ai-agent-wrapper-output/runs/x', updating: false, files: [], secrets: [] })),
    );
    const live = await startRun(page, view({ main: 'executing' }, 'executing'));
    await live.send(view({ ...DONE, 'api-worker': 'failed' }, 'failed'), { end: true });
    await expect(popup(page)).toContainText('2 of 3 agents finished');
    await expect(popup(page).getByRole('button', { name: 'Review the files' })).toHaveCount(0);
    await popup(page).getByRole('button', { name: 'Save this run' }).click();
    await expect(page.getByRole('region', { name: 'Save run' })).toBeVisible();
  });

  test('[P1] Not now closes it for good; a run opened after it ended has none', async ({ page }) => {
    const live = await startRun(page, view({ main: 'executing' }, 'executing'));
    await live.send(view(DONE, 'completed'), { end: true });
    await popup(page).getByRole('button', { name: 'Not now' }).click();
    await expect(popup(page)).toHaveCount(0);

    await page.route('**/api/runs/r9/events', (route) =>
      route.fulfill({
        status: 200, contentType: 'text/event-stream',
        body: `event: run\ndata: ${JSON.stringify({ ...view(DONE, 'completed'), run_id: 'r9' })}\n\n`,
      }),
    );
    await page.goto('/?run=r9');
    await expect(page.getByRole('button', { name: 'Save run' })).toBeVisible();
    await expect(popup(page)).toHaveCount(0);
  });
});
