import type { Page } from '@playwright/test';
import { test, expect } from '../support/merged-fixtures';
import { THEMES } from '../../frontend/lib/theme';

// The colour theme: white and gold unless another is chosen in Settings.

const root = (page: Page) => page.locator('html');
const colour = (page: Page, name: string) => root(page).evaluate((el, n) => getComputedStyle(el).getPropertyValue(n).trim(), `--theme-${name}`);

async function openPicker(page: Page) {
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  return page.getByRole('group', { name: 'Color theme' });
}

/** WCAG contrast between two #rrggbb colours. */
function contrast(a: string, b: string) {
  const light = (given: string) => {
    // The browser shortens #ffffff to #fff.
    const hex = given.length === 4 ? given.replace(/[0-9a-f]/gi, '$&$&') : given;
    const [r, g, bl] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [high, low] = [light(a), light(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
}

test.describe('Color theme', () => {
  test('[P0] white and gold by default; another choice shows at once and is kept', async ({ page }) => {
    await page.goto('/');
    await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
    const picker = await openPicker(page);
    await expect(picker.getByRole('radio', { name: 'White and gold' })).toBeChecked();
    await expect(picker.getByRole('radio')).toHaveCount(4);

    await picker.getByRole('radio', { name: 'Green' }).check();
    await expect(root(page)).toHaveAttribute('data-theme', 'green');
    await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(243, 250, 245)');

    await page.reload();
    await expect(root(page)).toHaveAttribute('data-theme', 'green');
    await expect((await openPicker(page)).getByRole('radio', { name: 'Green' })).toBeChecked();
  });

  test('[P1] a stored theme that does not exist falls back to white and gold', async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem('claude-wrapper-theme', 'plaid'));
    await page.goto('/');
    await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
    await expect((await openPicker(page)).getByRole('radio', { name: 'White and gold' })).toBeChecked();
  });

  test('[P0] white even on a computer in dark mode, until dark or matching it is chosen', async ({ page }) => {
    const body = page.locator('body');
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.goto('/');
    await expect(body).toHaveCSS('background-color', 'rgb(255, 255, 255)');
    await openPicker(page);
    const modes = page.getByRole('group', { name: 'Light or dark' });
    await expect(modes.getByRole('radio', { name: 'Light' })).toBeChecked();

    await modes.getByRole('radio', { name: 'Match my computer' }).check();
    await expect(body).toHaveCSS('background-color', 'rgb(23, 23, 26)');
    await page.emulateMedia({ colorScheme: 'light' });
    await expect(body).toHaveCSS('background-color', 'rgb(255, 255, 255)');

    await modes.getByRole('radio', { name: 'Dark' }).check();
    await expect(body).toHaveCSS('background-color', 'rgb(23, 23, 26)');
    await page.reload();
    await expect(body).toHaveCSS('background-color', 'rgb(23, 23, 26)');
  });

  for (const scheme of ['light', 'dark'] as const) {
    test(`[P0] every theme can be read, ${scheme}`, async ({ page }) => {
      await page.addInitScript((mode) => localStorage.setItem('claude-wrapper-mode', mode), scheme);
      await page.goto('/');
      const [bg, surface] = scheme === 'light' ? ['bg', 'surface'] : ['bg-dark', 'surface-dark'];
      const grey = scheme === 'light' ? '#6b6b7d' : '#b0a8c9';
      for (const { id } of THEMES) {
        await root(page).evaluate((el, theme) => { el.dataset.theme = theme; }, id);
        for (const back of [await colour(page, bg), await colour(page, surface)]) {
          expect(contrast(await colour(page, 'accent-ink'), back), `${id} accent text on ${back}`).toBeGreaterThanOrEqual(4.5);
          expect(contrast(await colour(page, 'accent-edge'), back), `${id} outline on ${back}`).toBeGreaterThanOrEqual(3);
          expect(contrast(grey, back), `${id} grey text on ${back}`).toBeGreaterThanOrEqual(4.5);
        }
        expect(contrast(await colour(page, 'on-accent'), await colour(page, 'accent')), `${id} button`).toBeGreaterThanOrEqual(4.5);
      }
    });
  }
});
