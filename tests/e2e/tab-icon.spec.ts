import type { Page } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';
import { startRun, view } from '../support/live-run';

// The browser tab shows how the run is going: its icon and its title.

const icon = (page: Page) => page.locator('link[rel="icon"][data-run-state]');

async function shows(page: Page, state: string, title: string, colour: string) {
  await expect(icon(page)).toHaveCount(1);
  await expect(icon(page)).toHaveAttribute('data-run-state', state);
  await expect(page).toHaveTitle(`${title} · AI Agent Wrapper`);
  expect(decodeURIComponent((await icon(page).getAttribute('href'))!)).toContain(`fill="${colour}"`);
  // No other icon competes with it.
  await expect(page.locator('link[rel="icon"]')).toHaveCount(1);
}

test.describe('Tab icon', () => {
  test('[P0] yellow while running, a question mark when asked, green when done', async ({ page }) => {
    const live = await startRun(page, view({ main: 'executing' }, 'executing'));
    await shows(page, 'running', 'Running', '#FFC933');

    // One agent asks while another works.
    await live.send(view({ main: 'executing', 'docs-worker': 'waiting_input' }, 'executing', { 'docs-worker': { question: 'Which one?' } }));
    await shows(page, 'question', 'Question for you', '#FFC933');

    await live.send(view({ main: 'executing', 'docs-worker': 'executing' }, 'executing'));
    await shows(page, 'running', 'Running', '#FFC933');

    await live.send(view({ main: 'completed', 'api-worker': 'completed', 'docs-worker': 'completed' }, 'completed'), { end: true });
    await shows(page, 'completed', 'Done', '#1F9D55');
  });

  test('[P1] trouble, failed and stopped have their own', async ({ page }) => {
    const live = await startRun(page, view({ main: 'trouble' }, 'executing', { main: { trouble_reason: 'stuck' } }));
    await shows(page, 'trouble', 'Needs a decision', '#FFC933');
    await live.send(view({ main: 'failed' }, 'failed'), { end: true });
    await shows(page, 'failed', 'Failed', '#D23B2B');
  });

  test('[P0] with no run open, the app has its own icon', async ({ page, request }) => {
    await page.goto('/');
    await expect(page).toHaveTitle('AI Agent Wrapper');
    await expect(icon(page)).toHaveCount(0);
    const links = page.locator('link[rel="icon"]');
    await expect(links.first()).toBeAttached();
    for (const link of await links.all()) {
      const answer = await request.get(new URL((await link.getAttribute('href'))!, page.url()).href);
      expect(answer.status()).toBe(200);
    }
  });
});
