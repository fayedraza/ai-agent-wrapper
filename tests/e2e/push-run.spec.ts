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
  project_root: '/work/shop', problem: null, not_a_repo: false, running: false, branch: 'main', has_commits: false, head: null,
  account: { login: 'dana', other_accounts: 1, problem: null }, remotes: [], files: [file('a.py'), file('b.py')],
  made_branch: null, suggested_repo: 'shop', suggested_branch: 'run/a-shop', suggested_message: 'Add files', last: null, ...more,
});
const record = (more: Record<string, unknown> = {}) => ({
  steps: ['create', 'connect', 'commit', 'push'], remote: 'origin', repo_url: 'https://github.com/dana/shop', branch: 'main',
  files: ['a.py', 'b.py'], commit: 'c', pull_request_url: null, error: null, done: true, dropped: false, earlier: [], ...more,
});
const origin = { name: 'origin', url: 'https://github.com/dana/shop.git', github: 'dana/shop', private: true, default_branch: 'main' };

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
    const { panel, sent } = await openPush(page, [preview()], [
      json(preview({ last: record({ files: ['a.py'], repo_url: 'https://github.com/dana/my-shop' }), files: [] })),
    ]);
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
    await expect(panel.getByRole('status')).toHaveText('Pushed 1 file to main.');
    await expect(panel.getByRole('status')).toBeFocused();
    await expect(panel.getByRole('link', { name: 'https://github.com/dana/my-shop' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(sent).toEqual([{
      new_repo: 'my-shop', private: true, remote: null, account: 'dana', on_branch: 'main', head: null, branch: null, message: 'Add files',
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
    await expect(panel.getByRole('checkbox', { name: 'Open a pull request' })).toBeChecked();
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await expect(panel.getByText('then open a pull request into main?', { exact: false })).toBeVisible();
    await expect(panel.getByText('Your project then stays on run/x.')).toBeVisible();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('link', { name: 'https://github.com/dana/shop/pull/7' })).toBeVisible();
    expect(sent[0]).toMatchObject({ new_repo: null, remote: 'origin', branch: 'run/x', pull_request: true });
  });

  test('[P0] a possible secret blocks until Push anyway', async ({ page }) => {
    const files = [
      file('a.py'), file('k.py', { secrets: ['GitHub token'] }),
      file('old.py', { can_push: false, ticked: false, notes: ['Already committed.'] }),
    ];
    const { panel, sent } = await openPush(page, [preview({ files })], [json(preview({ last: record(), files: [] }))]);
    await expect(panel.getByText('1 file already committed')).toBeVisible();
    await expect(panel.getByRole('checkbox', { name: 'Push old.py' })).toBeHidden();
    const risky = panel.getByRole('checkbox', { name: 'Push k.py', exact: true });
    await expect(risky).not.toBeChecked();
    await expect(panel.getByText('May contain a secret: GitHub token.')).toBeVisible();
    // Said again where the push is confirmed: leaving it out can break the code.
    const note = panel.getByRole('note');
    await expect(note).toContainText("1 file from this run won't be pushed");
    await expect(note).toContainText('k.py (may contain a secret: GitHub token)');
    await risky.check();
    await expect(panel.getByRole('button', { name: 'Check the files that may hold a secret' })).toBeVisible();
    await expect(note).toHaveCount(0);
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

  test('[P0] a public repo is confirmed as public, and a project with commits brings its main branch', async ({ page }) => {
    const { panel, sent } = await openPush(page, [preview({ has_commits: true, head: 'abc' })], [json(preview({ last: record(), files: [] }))]);
    await panel.getByRole('checkbox', { name: 'Private' }).uncheck();
    await expect(panel.getByText('Anyone on the internet will be able to see it.')).toBeVisible();
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await expect(panel.getByText('of dana/shop (public)?', { exact: false })).toBeVisible();
    await expect(panel.getByText("Your branch main goes too, as the new repo's main branch.")).toBeVisible();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('status')).toBeVisible();
    expect(sent[0]).toMatchObject({ private: false, new_repo: 'shop', branch: 'run/a-shop', head: 'abc' });
  });

  test('[P0] when the commit fails after the repo was made, trying again uses that repo', SKIP, async ({ page }) => {
    const failed = record({ steps: ['create', 'connect'], commit: null, done: false, error: 'lint failed' });
    const { panel, sent } = await openPush(
      page,
      [preview(), preview({ remotes: [origin], last: failed })],
      [json({ error_code: 'push.failed', message: 'lint failed' }, 502), json(preview({ remotes: [origin], last: record(), files: [] }))],
    );
    for (const attempt of [0, 1]) {
      await panel.getByRole('button', { name: 'Push 2 files…' }).click();
      await panel.getByRole('button', { name: 'Yes, push' }).click();
      if (attempt === 0) await expect(panel.getByRole('radio', { name: 'origin: dana/shop (private)' })).toBeChecked();
    }
    await expect(panel.getByRole('status')).toBeVisible();
    expect(sent[1]).toMatchObject({ new_repo: null, remote: 'origin' });
  });

  test('[P0] a push that can’t succeed can be stopped', async ({ page }) => {
    const failed = record({ steps: ['branch', 'commit'], branch: 'run/x', repo_url: null, done: false, error: 'not allowed' });
    const { panel, sent } = await openPush(
      page, [preview({ has_commits: true, last: failed, files: [] })],
      [json(preview({ has_commits: true, last: { ...failed, dropped: true, error: null } }))],
    );
    await expect(panel.getByText('not allowed')).toBeVisible();
    await panel.getByRole('button', { name: 'Stop this push' }).click();
    await expect(panel.getByText('The last push was stopped.')).toBeFocused();
    await expect(panel.getByText('Its commit is on your branch run/x', { exact: false })).toBeVisible();
    await expect(panel.getByRole('button', { name: 'Push 2 files…' })).toBeVisible();
    expect(sent).toEqual([{ drop: true }]);
  });

  test('[P0] appears once files are written, and the header follows the new branch', async ({ page }) => {
    let branch = 'main';
    const written = { ...run(false), agents: [{ ...run(false).agents[0], result: '@@file: a.py\n```\nx\n```\n@@end-file' }] };
    await page.route('**/api/projects/current', (route: Route) =>
      route.fulfill(json({ project: { path: '/work/shop', name: 'shop', branch, is_git: true }, locked: false, problem: null, suggestion: null })),
    );
    await page.route('**/api/runs/r1/events', (route: Route) =>
      route.fulfill({ status: 200, contentType: 'text/event-stream', body: `event: run\ndata: ${JSON.stringify(written)}\n\n` }),
    );
    const proposed = {
      path: 'a.py', agent_id: 'main', state: 'new', guessed: false, can_apply: true, ticked: true, notes: [], also_from: [],
      content: 'x', diff: null, content_hash: 'c', disk_hash: null, replaces: [], replaced_by: null, replaced_because: null,
    };
    await page.route('**/api/runs/r1/files', (route: Route) =>
      route.fulfill(json({ project_root: '/work/shop', files: [proposed], applied: [] })),
    );
    await page.route('**/api/runs/r1/push', (route: Route) => {
      if (route.request().method() === 'GET') return route.fulfill(json(preview({ has_commits: true, remotes: [origin] })));
      branch = 'run/a-shop';
      return route.fulfill(json(preview({ last: record({ branch }), files: [] })));
    });
    await page.goto('/?run=r1');
    await expect(page.getByTestId('current-branch')).toContainText('main');
    const files = page.getByRole('region', { name: 'Review files' });
    await page.getByRole('button', { name: 'Review files' }).click();
    await expect(page.getByRole('button', { name: 'Push to GitHub' })).toHaveCount(0);
    await files.getByRole('button', { name: 'Write 1 file…' }).click();
    await files.getByRole('button', { name: 'Yes, write 1 file' }).click();
    await files.getByRole('button', { name: 'Next: push to GitHub' }).click();
    const panel = page.getByRole('region', { name: 'Push to GitHub' });
    await panel.getByRole('button', { name: 'Push 2 files…' }).click();
    await panel.getByRole('button', { name: 'Yes, push' }).click();
    await expect(panel.getByRole('status')).toBeVisible();
    await expect(page.getByTestId('current-branch')).toContainText('run/a-shop');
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
    await expect(panel).toBeFocused();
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
