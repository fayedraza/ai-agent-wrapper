import type { Page, Route } from '@playwright/test';
import { expect, test } from '../support/merged-fixtures';

function json(body: unknown, status = 200) {
  return { status, contentType: 'application/json', body: JSON.stringify(body) };
}

async function mockProject(page: Page) {
  await page.route('**/api/projects/current', (route: Route) =>
    route.fulfill(
      json({
        project: { path: '/tmp/my-app', name: 'my-app', branch: 'main', repo_root: '/tmp/my-app' },
        locked: false,
        problem: null,
        suggestion: null,
        allow_file_urls: false,
        git_available: true,
      }),
    ),
  );
}

function sse(events: unknown[]) {
  return {
    status: 200,
    contentType: 'text/event-stream',
    body: events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''),
  };
}

async function mockProviders(page: Page) {
  await page.route('**/api/llm/providers', (route: Route) =>
    route.fulfill(
      json({
        active_provider: 'gemini',
        active_model: 'gemini-3.8-flash',
        active_base_url: null,
        model_source: 'App Settings (Google Gemini)',
        providers: [
          {
            id: 'gemini',
            label: 'Google Gemini',
            env_var: 'GEMINI_API_KEY',
            alt_env_vars: ['GOOGLE_API_KEY'],
            configured: true,
            key_source: 'ui',
            key_hint: 'AIza…1234',
            requires_api_key: true,
            default_model: 'gemini-3.8-flash',
            default_base_url: null,
            supports_base_url: false,
            suggested_models: [{ id: 'gemini-3.8-flash', label: 'Gemini 3.8 Flash' }],
          },
        ],
      }),
    ),
  );
}

test.describe('Regular chat & custom files', () => {
  test('[P0] switches between Agentic workflow and Regular chat, attaches custom files, streams reply, and writes proposed edits on the right', async ({
    page,
  }) => {
    await mockProject(page);
    await mockProviders(page);

    await page.route('**/api/projects/files', (route: Route) =>
      route.fulfill(
        json({
          project_root: '/tmp/my-app',
          files: ['README.md', 'src/app.py', 'docs/guide.md'],
          omitted: 0,
        }),
      ),
    );

    const chatPayloads: unknown[] = [];
    const proposedFile = {
      path: 'src/app.py',
      agent_id: 'quick-chat',
      state: 'changed',
      guessed: false,
      can_apply: true,
      ticked: true,
      notes: [],
      also_from: [],
      replaces: [],
      replaced_by: null,
      replaced_because: 'Return hello instead of hi',
      content: "def greet():\n    return 'hello'\n",
      diff: "--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n def greet():\n-    return 'hi'\n+    return 'hello'",
      added: 1,
      removed: 1,
      content_hash: 'h-new',
      disk_hash: 'h-old',
    };

    await page.route('**/api/chat/stream', async (route: Route) => {
      chatPayloads.push(route.request().postDataJSON());
      await route.fulfill(
        sse([
          { type: 'meta', provider: 'gemini', model: 'gemini-3.8-flash', custom_files: ['src/app.py'] },
          { type: 'delta', text: 'Updated `src/app.py` to return hello.' },
          {
            type: 'done',
            full_text: 'Updated `src/app.py` to return hello.',
            display_text: 'Updated `src/app.py` to return hello.',
            files: [proposedFile],
            new_top_level_dirs: [],
            input_tokens: 100,
            output_tokens: 20,
          },
        ]),
      );
    });

    const applyPayloads: unknown[] = [];
    await page.route('**/api/chat/apply', async (route: Route) => {
      applyPayloads.push(route.request().postDataJSON());
      await route.fulfill(json({ project_root: '/tmp/my-app', written: ['src/app.py'] }));
    });

    await page.route('**/api/chat/review', async (route: Route) => {
      await route.fulfill(
        json({
          project_root: '/tmp/my-app',
          display_text: 'Updated `src/app.py` to return hello.',
          files: [{ ...proposedFile, state: 'same', can_apply: false, ticked: false, notes: ['Already in the project.'] }],
          new_top_level_dirs: [],
        }),
      );
    });

    await page.goto('/');

    // Starts in Agentic workflow with the mode switch visible.
    await expect(page.getByRole('button', { name: 'Agentic workflow' })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByRole('button', { name: 'Decompose task' })).toBeVisible();

    // Switch to Regular chat.
    await page.getByRole('button', { name: 'Regular chat' }).click();
    await expect(page.getByTestId('quick-chat-view')).toBeVisible();

    // Open the right-side Context & custom files dropdown and pick src/app.py.
    const dropdown = page.getByTestId('chat-context-dropdown');
    await dropdown.getByRole('button', { name: /Context & custom files/ }).click();
    await dropdown.getByRole('checkbox', { name: 'src/app.py' }).check();

    // Send a chat message.
    await page.getByLabel('Message your AI model').fill('Change greet() to return hello');
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    await expect(page.getByTestId('chat-message-assistant')).toContainText('Updated src/app.py to return hello.');
    expect(chatPayloads).toEqual([
      {
        messages: [{ role: 'user', content: 'Change greet() to return hello' }],
        include_repo_context: true,
        custom_files: ['src/app.py'],
      },
    ]);

    // Right-side proposed files panel shows the diff and lets us write it.
    const filesPanel = page.getByTestId('chat-files-panel');
    await expect(filesPanel).toContainText('Proposed changes (1)');
    await expect(filesPanel).toContainText('src/app.py');
    await filesPanel.getByRole('button', { name: 'Write 1 file…' }).click();
    await filesPanel.getByRole('button', { name: 'Yes, write' }).click();

    await expect(filesPanel).toContainText('Wrote 1 file');
    expect(applyPayloads).toEqual([
      {
        files: [
          {
            path: 'src/app.py',
            content: proposedFile.content,
            disk_hash: 'h-old',
          },
        ],
      },
    ]);

    // Push to GitHub button appears immediately after writing files from chat.
    await expect(page.getByTestId('chat-push-container').getByRole('button', { name: 'Push to GitHub' })).toBeVisible();
  });

  test('[P0] Agentic workflow sends selected custom files to decompose', async ({ page }) => {
    await mockProject(page);
    await mockProviders(page);

    await page.route('**/api/projects/files', (route: Route) =>
      route.fulfill(
        json({
          project_root: '/tmp/my-app',
          files: ['README.md', 'docs/guide.md'],
          omitted: 0,
        }),
      ),
    );

    const decomposeBodies: unknown[] = [];
    await page.route('**/api/meta-planner/decompose', async (route: Route) => {
      decomposeBodies.push(route.request().postDataJSON());
      await route.fulfill(
        json({
          plan_id: 'plan-custom',
          agents: [],
          aggregate_estimated_tokens: 0,
          aggregate_estimated_duration_seconds: 0,
          aggregate_estimated_cost_usd: 0,
        }),
      );
    });

    await page.goto('/');
    const dropdown = page.getByTestId('agentic-custom-files-dropdown');
    await dropdown.getByRole('button', { name: /Include custom files/ }).click();
    await dropdown.getByRole('checkbox', { name: 'docs/guide.md' }).check();

    await page.getByLabel('Describe the task you want to get done').fill('Update guide');
    await page.getByRole('button', { name: 'Decompose task' }).click();

    await expect.poll(() => decomposeBodies.length).toBe(1);
    expect(decomposeBodies[0]).toEqual({
      intent: 'Update guide',
      extra_files: ['docs/guide.md'],
    });
  });
});
