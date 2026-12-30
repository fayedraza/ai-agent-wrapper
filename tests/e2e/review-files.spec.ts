import type { Page, Route } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';

// Story 6.1: review a run's proposed files and write the ticked ones. All
// mocked: nothing is written to the project.

const json = (body: unknown, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });
const ROOT = '/work/shop';

const run = (result: string, status = 'completed') => ({
  run_id: 'r1', plan_id: 'p', intent: 'add login', model: 'm', model_source: null, status,
  created_at: '2026-12-28T10:00:00Z', finished_at: status === 'completed' ? '2026-12-28T10:05:00Z' : null, can_resume: false,
  agents: [{
    agent_id: 'main', responsibility: 'main work', depends_on: [], nodes: [], status, result, error: null,
    input_tokens: 1, output_tokens: 1, started_at: null, finished_at: null,
  }],
});
const WITH_FILES = '@@file: a.py\n```\nx\n```\n@@end-file';

const file = (path: string, more: Record<string, unknown> = {}) => ({
  path, agent_id: 'main', state: 'new', guessed: false, can_apply: true, ticked: true, notes: [], also_from: [], replaces: [], replaced_by: null, replaced_because: null,
  content: `content of ${path}\n`, diff: null, content_hash: `c-${path}`, disk_hash: null, ...more,
});
const review = (files: unknown[], applied: unknown[] = []) => ({ project_root: ROOT, files, applied });

async function openFiles(page: Page, reviews: unknown[], answer: () => ReturnType<typeof json>, result = WITH_FILES) {
  const writes: { files: { path: string; agent_id: string }[] }[] = [];
  let reads = 0;
  await page.route('**/api/runs/r1/events', (route: Route) =>
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: `event: run\ndata: ${JSON.stringify(run(result))}\n\n` }),
  );
  await page.route('**/api/runs/r1/files', (route: Route) => {
    if (route.request().method() === 'GET') return route.fulfill(json(reviews[Math.min(reads++, reviews.length - 1)]));
    writes.push(route.request().postDataJSON());
    return route.fulfill(answer());
  });
  await page.goto('/?run=r1');
  await page.getByRole('button', { name: 'Review files' }).click();
  return { panel: page.getByRole('region', { name: 'Review files' }), writes };
}

test.describe('Review files', () => {
  test('[P0] writes only the ticked files, after a confirm, and lists them', async ({ page }) => {
    const shown = review([
      file('src/a.py'),
      file('b.py'),
      file('old.py', { state: 'changed', ticked: false, disk_hash: 'd', diff: '--- a/old.py\n+++ b/old.py\n@@ -1 +1 @@\n-one\n+two' }),
    ]);
    const { panel, writes } = await openFiles(page, [shown], () =>
      json(review([file('src/a.py', { state: 'same', can_apply: false, ticked: false })], [
        { path: 'src/a.py', agent_id: 'main', at: 'x', now: 'unchanged' },
        { path: 'old.py', agent_id: 'main', at: 'x', now: 'changed' },
      ])),
    );

    await expect(panel.getByText("doesn't run or test this code", { exact: false })).toBeVisible();
    await expect(panel.getByRole('checkbox', { name: 'Write src/a.py from main' })).toBeChecked();
    await panel.getByRole('checkbox', { name: 'Write b.py from main' }).uncheck();
    const old = panel.getByRole('checkbox', { name: 'Write old.py from main' });
    await expect(old).not.toBeChecked();
    await panel.getByText('Show changes').click();
    await expect(panel.getByLabel('Changes to old.py from main')).toContainText('+two');
    await old.check();

    await panel.getByRole('button', { name: 'Write 2 files…' }).click();
    await expect(panel.getByText('1 file already there will be replaced.', { exact: false })).toBeVisible();
    expect(writes).toEqual([]);
    const yes = panel.getByRole('button', { name: 'Yes, write 2 files' });
    await expect(yes).toBeFocused();
    await page.keyboard.press('Enter');

    await expect(panel.getByRole('status')).toHaveText(`Wrote 2 files to ${ROOT}.`);
    await expect(panel.getByRole('status')).toBeFocused();
    expect(writes).toEqual([{ files: [
      { path: 'src/a.py', agent_id: 'main', content_hash: 'c-src/a.py', disk_hash: null },
      { path: 'old.py', agent_id: 'main', content_hash: 'c-old.py', disk_hash: 'd' },
    ] }]);
    const written = panel.getByRole('list', { name: 'Written from this run' });
    await expect(written).toContainText('src/a.py (written)');
    await expect(written).toContainText('old.py (written, then changed)');
  });

  test('[P0] updated files start ticked, with the lines each adds and removes', async ({ page }) => {
    const shown = review([
      file('new.py', { added: 10, removed: 0 }),
      file('old.py', { state: 'changed', disk_hash: 'd', diff: 'x', added: 3, removed: 2 }),
      file('risky.py', { state: 'changed', ticked: false, disk_hash: 'e', diff: 'x', added: 5, removed: 1, notes: ['The file changed since the agent read it.'] }),
    ]);
    const { panel } = await openFiles(page, [shown], () => json(review([])));
    await expect(panel.getByRole('checkbox', { name: 'Write old.py from main' })).toBeChecked();
    await expect(panel.getByRole('checkbox', { name: 'Write risky.py from main' })).not.toBeChecked();
    await expect(panel.getByRole('listitem').nth(1)).toContainText('+3 −2');
    const total = panel.getByTestId('files-ticked');
    await expect(total).toContainText('2 files ticked: 1 new, 1 updated');
    await expect(total).toContainText('+13 −2');
    await panel.getByRole('checkbox', { name: 'Write risky.py from main' }).check();
    await expect(total).toContainText('3 files ticked: 1 new, 2 updated');
    await expect(total).toContainText('+18 −3');
  });

  test('[P0] two versions of one file are a choice', async ({ page }) => {
    const shown = review([
      file('a.py', { ticked: false, also_from: [{ agent_id: 'other', path: 'a.py' }] }),
      file('a.py', { ticked: false, agent_id: 'other', also_from: [{ agent_id: 'main', path: 'a.py' }] }),
    ]);
    const { panel, writes } = await openFiles(page, [shown], () => json(review([])));
    await expect(panel.getByText('Also proposed by other. Choose one.')).toBeVisible();
    await panel.getByRole('button', { name: 'Tick files to write' }).focus();
    await page.keyboard.press('Enter');
    await expect(panel.getByRole('group', { name: 'Confirm writing' })).toHaveCount(0);
    const mine = panel.getByRole('checkbox', { name: 'Write a.py from main' });
    await mine.check();
    await panel.getByRole('checkbox', { name: 'Write a.py from other' }).check();
    await expect(mine).not.toBeChecked();
    await panel.getByRole('button', { name: 'Write 1 file…' }).click();
    await panel.getByRole('button', { name: 'Yes, write 1 file' }).click();
    await expect.poll(() => writes.map((w) => w.files.map((f) => f.agent_id))).toEqual([['other']]);
  });

  test('[P0] a corrected file is one row, ticked, with the earlier version tucked under it', async ({ page }) => {
    const shown = review([
      file('a.py', { ticked: false, agent_id: 'builder', also_from: [{ agent_id: 'main', path: 'a.py' }], replaced_by: 'main', replaced_because: 'It lost the last page.' }),
      file('a.py', { also_from: [{ agent_id: 'builder', path: 'a.py' }], replaces: ['builder'] }),
      file('b.py', { state: 'same', can_apply: false, ticked: false, notes: ['Already in the project.'] }),
    ]);
    const { panel, writes } = await openFiles(page, [shown], () => json(review([])));
    await expect(panel.getByText('Corrected by main, after seeing the version from builder.')).toBeVisible();
    await expect(panel.getByText('Choose one', { exact: false })).toHaveCount(0);
    const later = panel.getByRole('checkbox', { name: 'Write a.py from main' });
    const earlier = panel.getByRole('checkbox', { name: 'Write a.py from builder' });
    await expect(later).toBeChecked();
    await expect(earlier).toBeHidden();
    // Files with nothing to decide are out of the way too.
    await expect(panel.getByRole('checkbox', { name: 'Write b.py from main' })).toBeHidden();
    await expect(panel.getByText('1 file already in the project')).toBeVisible();

    await panel.getByText('Use an earlier version instead').click();
    await expect(panel.getByText('Why it was replaced: It lost the last page.')).toBeVisible();
    await earlier.check();
    await expect(later).not.toBeChecked();
    await panel.getByRole('button', { name: 'Write 1 file…' }).click();
    await panel.getByRole('button', { name: 'Yes, write 1 file' }).click();
    await expect.poll(() => writes.map((w) => w.files.map((f) => f.agent_id))).toEqual([['builder']]);
  });

  test('[P0] files that can’t be written say why and can’t be ticked', async ({ page }) => {
    const shown = review([
      file('../x', { state: 'refused', can_apply: false, ticked: false, notes: ['The path is outside the project.'] }),
      file('cut.py', { state: 'incomplete', can_apply: false, ticked: false, notes: ["The agent's reply has no clear end for this file, so it may be incomplete."] }),
    ]);
    const { panel } = await openFiles(page, [shown], () => json({}));
    await expect(panel.getByText('The path is outside the project.')).toBeVisible();
    await expect(panel.getByText('no clear end for this file', { exact: false })).toBeVisible();
    for (const box of await panel.getByRole('checkbox').all()) await expect(box).toBeDisabled();
  });

  test(
    '[P0] a change since the review writes nothing and reloads it',
    { annotation: [{ type: 'skipNetworkMonitoring' }] },
    async ({ page }) => {
      const message = 'Something changed since you reviewed these files, so nothing was written. Review them again.';
      const { panel } = await openFiles(
        page,
        [review([file('a.py')]), review([file('a.py', { state: 'changed', ticked: false, disk_hash: 'd', diff: 'x' })])],
        () => json({ error_code: 'files.changed', message }, 409),
      );
      await panel.getByRole('button', { name: 'Write 1 file…' }).click();
      await panel.getByRole('button', { name: 'Yes, write 1 file' }).click();
      await expect(panel.getByRole('alert')).toHaveText(message);
      await expect(panel.getByText('Changes an existing file', { exact: false })).toBeVisible();
      await expect(panel.getByRole('checkbox', { name: 'Write a.py from main' })).not.toBeChecked();
    },
  );

  test(
    '[P0] a failed write says so, reads the files again and keeps the ticks that still apply',
    { annotation: [{ type: 'skipNetworkMonitoring' }] },
    async ({ page }) => {
      const message = "Writing the files failed, and these weren't put back: a.py. Check them by hand.";
      const { panel } = await openFiles(
        page,
        [
          review([file('a.py'), file('b.py'), file('c.py')]),
          review([file('a.py', { state: 'changed', ticked: false, disk_hash: 'd', diff: null }), file('b.py'), file('c.py')]),
        ],
        () => json({ error_code: 'files.write_failed', message }, 500),
      );
      await panel.getByRole('checkbox', { name: 'Write c.py from main' }).uncheck();
      await panel.getByRole('button', { name: 'Write 2 files…' }).click();
      await panel.getByRole('button', { name: 'Yes, write 2 files' }).click();
      await expect(panel.getByRole('alert')).toHaveText(message);
      await expect(panel.getByRole('alert')).toBeFocused();
      await expect(panel.getByText('Changes an existing file', { exact: false })).toBeVisible();
      for (const [name, on] of [['a.py', false], ['b.py', true], ['c.py', false]] as const) {
        await expect(panel.getByRole('checkbox', { name: `Write ${name} from main` })).toBeChecked({ checked: on });
      }
      await panel.getByText('Show content').first().click();
      await expect(panel.getByText('Too long to compare here', { exact: false })).toBeVisible();
      await expect(panel.getByLabel('Content of a.py from main')).toHaveText('content of a.py');
    },
  );

  test('[P1] cancelling the confirm writes nothing and gives focus back', async ({ page }) => {
    const { panel, writes } = await openFiles(page, [review([file('a.py')])], () => json({}));
    await panel.getByRole('button', { name: 'Write 1 file…' }).click();
    await panel.getByRole('button', { name: 'Cancel' }).click();
    await expect(panel.getByRole('button', { name: 'Write 1 file…' })).toBeFocused();
    expect(writes).toEqual([]);
  });

  test('[P1] a run without files has no review, an older one may', async ({ page }) => {
    await openFiles(page, [review([])], () => json({}), '### `Dockerfile`\n```\nFROM x\n```');
    await expect(page.getByText('No complete files were found', { exact: false })).toBeVisible();

    await page.route('**/api/runs/r2/events', (route: Route) =>
      route.fulfill({
        status: 200, contentType: 'text/event-stream',
        body: `event: run\ndata: ${JSON.stringify({ ...run('Just a plan.'), run_id: 'r2' })}\n\n`,
      }),
    );
    await page.goto('/?run=r2');
    await expect(page.getByRole('button', { name: 'Save run' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Review files' })).toHaveCount(0);
  });
});
