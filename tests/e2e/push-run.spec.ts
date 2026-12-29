import type { Page, Route } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';

// Story 6.2: push the files written from a run. All mocked: no git command
// runs and nothing reaches GitHub.

const json = (body: unknown, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });
const SKIP = { annotation: [{ type: 'skipNetworkMonitoring' }] };

const run = (files_written: boolean) => ({
  run_id: 'r1', plan_id: 'p', intent: 'a shop', model: 'm', model_source: null, status: 'completed',
  created_at: '2026-12-29T10:00:00Z', finished_at: '2026-12-29T10:05:00Z', can_resume: false, files_written,
  agents: [{
    agent_id: 'main', responsibility: 'main work', depends_on: [], nodes: [], status: 'completed', result: 'Done', error: null,
    input_tokens: 1, output_tokens: 1, started_at: null, finished_at: null,
  }],
});
const file = (path: string, more: Record<string, unknown> = {}) => ({
  path, kind: 'written', can_push: true, ticked: true, notes: [], secrets: [], hash: `h-${path}`, ...more,
});
const preview = (more: Record<string, unknown> = {}) => ({
  project_root: '/work/shop', problem: null, not_a_repo: false, running: false, branch: 'main', has_commits: false,
  account: { login: 'dana', other_accounts: 1, problem: null }, remotes: [], files: [file('a.py'), file('b.py')],
  made_branch: null, suggested_repo: 'shop', suggested_branch: 'run/a-shop', suggested_message: 'Add files', last: null, ...more,
});
const record = (more: Record<string, unknown> = {}) => ({
  steps: ['create', 'connect', 'commit', 'push'], remote: 'origin', repo_url: 'https://github.com/dana/shop', branch: 'main',
  files: ['a.py', 'b.py'], commit: 'c', pull_request_url: null, error: null, done: true, ...more,
});
const origin = { name: 'origin', url: 'https://github.com/dana/shop.git', github: 'dana/shop', private: true };

async function openPush(page: Page, previews: unknown[], answers: ReturnType<typeof json>[] = []) {
  const sent: Record<string, unknown>[] = [];
  let reads = 0;
  await page.route('**/api/runs/r1/events', (route: Route) =>
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: `event: run\ndata: ${JSON.stringify(run(true))}\n\n` }),
  );
  await page.route('**/api/runs/r1/push', (route: Route) => {
    if (route.request().method() === 'GET') return route.fulfill(json(previews[Math.min(reads++, previews.length - 1)]));
    sent.push(route.request().postDataJSON());
    return route.fulfill(answers[sent.length - 1]);
  });
  await page.goto('/?run=r1');
  await page.getByRole('button', { name: 'Push to GitHub' }).click();
  return { panel: page.getByRole('region', { name: 'Push to GitHub' }), sent };
}

test.describe('Push to GitHub', () => {
  test('[P0] a new private repo: everything is shown, then confirmed, then linked', async ({ page }) => {
    const { panel, sent } = await openPush(page, [preview()], [json(preview({ last: record(), files: [] }))]);
    await expect(panel.getByText('GitHub account: dana', { exact: false })).toContainText('gh auth switch');
    await expect(panel.getByLabel('Repo name')).toHaveValue('shop');
    await expect(panel.getByRole('checkbox', { name: 'Private' })).toBeChecked();
    await expect(panel.getByText('Branch: main')).toBeVisible();
    await panel.getByLabel('Repo name').fill('my-shop');
    await panel.getByRole('checkbox', { name: 'Push b.py' }).uncheck();
    await panel.getByRole('button', { name: 'Push 1 file…' }).click();
    await expect(panel.getByText('Commit 1 file and push to branch main of dana/my-shop (private)?')).toBeVisible();
    expect(sent).toEqual([]);
    await expect(panel.getByRole('button', { name: 'Yes, push' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(panel.getByRole('status')).toHaveText('Pushed 2 files to main.');
    await expect(panel.getByRole('status')).toBeFocused();
    await expect(panel.getByRole('link', { name: 'https://github.com/dana/shop' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(sent).toEqual([{
      new_repo: 'my-shop', private: true, remote: null, account: 'dana', branch: null, message: 'Add files',
      files: [{ path: 'a.py', hash: 'h-a.py', push_anyway: false }], pull_request: false,
    }]);
  });

  test('[P0] an existing repo gets a new branch, with a pull request if asked', async ({ page }) => {
    const { panel, sent } = await openPush(page, [preview({ has_commits: true, remotes: [origin] })], [
      json(preview({ last: record({ branch: 'run/x', pull_request_url: 'https://github.com/dana/shop/pull/7' }), files: [] })),
    ]);
    await expect(panel.getByRole('radio', { name: 'origin: dana/shop (private)' })).toBeChecked();
    await expect(panel.getByText('Commits already on this branch go along too', { exact: false })).toBeVisible();
    await panel.getByLabel('New branch, made from main').fill('run/x');
    await panel.getByRole('checkbox', { name: 'Open a pull request' }).check();
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await expect(panel.getByText('then open a pull request?', { exact: false })).toBeVisible();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('link', { name: 'https://github.com/dana/shop/pull/7' })).toBeVisible();
    expect(sent[0]).toMatchObject({ new_repo: null, remote: 'origin', branch: 'run/x', pull_request: true });
  });

  test('[P0] a possible secret blocks until Push anyway', async ({ page }) => {
    const files = [file('a.py'), file('k.py', { secrets: ['GitHub token'] })];
    const { panel, sent } = await openPush(page, [preview({ files })], [json(preview({ last: record(), files: [] }))]);
    const risky = panel.getByRole('checkbox', { name: 'Push k.py', exact: true });
    await expect(risky).not.toBeChecked();
    await expect(panel.getByText('May contain a secret: GitHub token.')).toBeVisible();
    await risky.check();
    await expect(panel.getByRole('button', { name: 'Check the files that may hold a secret' })).toBeVisible();
    await panel.getByRole('checkbox', { name: 'Push k.py anyway' }).check();
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('status')).toBeVisible();
    expect(sent[0].files).toEqual([
      { path: 'a.py', hash: 'h-a.py', push_anyway: false }, { path: 'k.py', hash: 'h-k.py', push_anyway: true },
    ]);
  });

  test('[P0] a rejected push shows what was done, and Retry only goes on', SKIP, async ({ page }) => {
    const failed = record({ steps: ['branch', 'commit'], branch: 'run/x', repo_url: null, done: false, error: 'not allowed' });
    const { panel, sent } = await openPush(
      page,
      [preview({ has_commits: true, remotes: [origin] }), preview({ has_commits: true, remotes: [origin], last: failed, files: [] })],
      [json({ error_code: 'push.failed', message: 'not allowed' }, 502), json(preview({ last: { ...failed, steps: ['branch', 'commit', 'push'], done: true, error: null }, files: [] }))],
    );
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('alert')).toHaveText('not allowed');
    await expect(panel.getByRole('alert')).toBeFocused();
    await expect(panel.getByRole('list', { name: 'Finished steps' })).toHaveText(/Branch created.*Files committed/);
    await expect(panel.getByRole('textbox')).toHaveCount(0);
    await panel.getByRole('button', { name: 'Retry the push' }).click();
    await expect(panel.getByRole('status')).toHaveText('Pushed 2 files to run/x.');
    expect(sent[1]).toEqual({ resume: true });
  });

  test('[P1] a refusal keeps what was typed', SKIP, async ({ page }) => {
    const { panel } = await openPush(page, [preview()], [json({ error_code: 'push.failed', message: 'Name already exists' }, 502)]);
    await panel.getByLabel('Repo name').fill('taken');
    await panel.getByRole('checkbox', { name: 'Push b.py' }).uncheck();
    await panel.getByRole('button', { name: 'Push 1 file…' }).click();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('alert')).toHaveText('Name already exists');
    await expect(panel.getByLabel('Repo name')).toHaveValue('taken');
    await expect(panel.getByRole('checkbox', { name: 'Push b.py' })).not.toBeChecked();
  });

  test('[P1] without gh, existing remotes still work and it says how to fix it', async ({ page }) => {
    const account = { login: null, other_accounts: 0, problem: 'Run `gh auth login` in your terminal.' };
    const { panel } = await openPush(page, [preview({ account, has_commits: true, remotes: [origin] })]);
    await expect(panel.getByText(account.problem)).toBeVisible();
    await expect(panel.getByRole('radio', { name: 'A new GitHub repo' })).toBeDisabled();
    await expect(panel.getByRole('checkbox', { name: 'Open a pull request' })).toHaveCount(0);
    await expect(panel.getByRole('button', { name: 'Push 2 files…' })).toHaveAttribute('aria-disabled', 'false');
  });

  test('[P1] a folder that is not a repo can become one', async ({ page }) => {
    const { panel, sent } = await openPush(
      page,
      // As the backend answers outside a repo: nothing is suggested yet.
      [preview({
        not_a_repo: true, problem: "This project isn't a git repo yet.", files: [], branch: null,
        account: { login: null, other_accounts: 0, problem: null }, suggested_repo: '', suggested_branch: '', suggested_message: '',
      })],
      [json(preview())],
    );
    await panel.getByRole('button', { name: 'Create a git repo here' }).click();
    await expect(panel.getByLabel('Repo name')).toHaveValue('shop');
    await expect(panel.getByRole('button', { name: 'Push 2 files…' })).toBeVisible();
    expect(sent).toEqual([{ init: true }]);
  });

  test('[P1] a problem, a push still running, and nothing to push', async ({ page }) => {
    const { panel } = await openPush(page, [
      preview({ problem: 'A merge is under way.' }), preview({ running: true, last: record({ steps: ['create'], done: false, commit: null }) }), preview({ files: [] }),
    ]);
    await expect(panel.getByText('A merge is under way.')).toBeVisible();
    await panel.getByRole('button', { name: 'Check again' }).click();
    await expect(panel.getByText('This push is still running.')).toBeVisible();
    await expect(panel.getByText('✓ Repo created')).toBeVisible();
    await panel.getByRole('button', { name: 'Check again' }).click();
    await expect(panel.getByText('There is nothing new to push from this run.')).toBeVisible();
  });

  test('[P0] not offered before files were written', async ({ page }) => {
    await page.route('**/api/runs/r1/events', (route: Route) =>
      route.fulfill({ status: 200, contentType: 'text/event-stream', body: `event: run\ndata: ${JSON.stringify(run(false))}\n\n` }),
    );
    await page.goto('/?run=r1');
    await expect(page.getByRole('button', { name: 'Save run' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Push to GitHub' })).toHaveCount(0);
  });
});
