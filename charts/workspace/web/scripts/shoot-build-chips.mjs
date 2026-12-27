#!/usr/bin/env node
/**
 * Build chips in the chat transcript (#1159): a chat that started one Build
 * and one that started several with mixed statuses (running, needs you,
 * failed, done, plus one the Linked work list does not have and one still
 * starting). Mocks /api/hypervisor, so it needs no seeded backend; shoots
 * desktop (1280x800) and phone (390x844).
 *
 * Usage: SHOT_BASE=http://127.0.0.1:$PORT/next node scripts/shoot-build-chips.mjs [out]
 *        SKIN=default shows the Slate skin; unset keeps the product default.
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const TAG = process.env.SKIN ? `-${process.env.SKIN}` : '';
const now = Math.floor(Date.now() / 1000);

const CONFIG = {
  enabled: true, defaultAssistant: 'claude', workdir: '/home/dev', readOnly: false,
  assistants: [{ id: 'claude', label: 'Claude', default: true, model: 'opus' }],
};
const THREADS = [
  { id: 'th-one', title: 'Add a health check', assistant: 'claude', status: 'idle', created_at: now - 3000, updated_at: now - 60 },
  { id: 'th-many', title: 'Release prep', assistant: 'claude', status: 'idle', created_at: now - 9000, updated_at: now - 120 },
];

const build = (task_id, title, status, phase, extra = {}) => ({
  kind: 'build', id: `build:${task_id}`, task_id, title, status, phase, failed: false,
  created_at: now - 900, ended_at: phase === 'done' ? now - 120 : null, assistant: 'claude', model: '',
  branch: '', worktree: '', waiting_reason: '', watched: true, pr: null, linked_by: 'origin', ...extra,
});
const LINKED = {
  'th-one': [build('1798406661-a1b2c3d4', 'Add a /healthz endpoint and a unit test for it', 'running', 'running')],
  'th-many': [
    build('1798406700-0000aaaa', 'Refactor the auth middleware to share the Bearer-token check', 'waiting-for-input', 'waiting'),
    build('1798406701-0000bbbb', 'Bump the Helm chart and regenerate the README table', 'running', 'running'),
    build('1798406702-0000cccc', 'Fix the flaky webhook signature test', 'error', 'done', { failed: true }),
    build('1798406703-0000dddd', 'Polish the onboarding animation', 'completed', 'done',
      { pr: { number: 1187, url: 'https://github.com/example/app/pull/1187', repo: 'example/app' } }),
  ],
};

function transcript(id) {
  let seq = 0;
  const ev = (o) => ({ seq: (seq += 1), ts: now - 1000 + seq, ...o });
  const say = (role, text) => ev({ role, type: 'message', text });
  const start = (toolId, prompt, taskId) => [
    ev({ role: 'assistant', type: 'tool_call', tool_id: toolId, tool: { name: 'mcp__dashboard__create_task', input: { prompt, isolate: true } } }),
    ...(taskId === undefined ? [] : [ev({ role: 'system', type: 'tool_result', tool_use_id: toolId,
      text: JSON.stringify({ task_id: taskId, status: 'running', prompt }, null, 2) })]),
  ];
  if (id === 'th-one') {
    return [
      say('user', 'Add a /healthz endpoint to the server, with a test. Run it as a Build.'),
      say('assistant', 'Starting a Build for it in its own worktree.'),
      ...start('c1', 'Add a /healthz endpoint and a unit test for it', '1798406661-a1b2c3d4'),
      say('assistant', "It's running. I'll tell you when it finishes, or open it from the chip above."),
    ];
  }
  return [
    say('user', 'Kick off the release prep: auth refactor, chart bump, the flaky webhook test, and the onboarding polish.'),
    say('assistant', 'Starting one Build per change.'),
    ...start('c1', 'Refactor the auth middleware to share the Bearer-token check', '1798406700-0000aaaa'),
    ...start('c2', 'Bump the Helm chart and regenerate the README table', '1798406701-0000bbbb'),
    ...start('c3', 'Fix the flaky webhook signature test', '1798406702-0000cccc'),
    ...start('c4', 'Polish the onboarding animation', '1798406703-0000dddd'),
    say('assistant', 'Four are under way. The auth refactor is asking you a question.'),
    say('user', 'Also re-run the old docs Build, and start one for the changelog.'),
    ...start('c5', 'Rebuild the docs site', '1798000000-0ldd0c5'),
    ...start('c6', 'Write the changelog for v1.111.0'),
  ];
}

async function mockHv(page) {
  const json = (r, body) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
  // Everything else answers 404, never the real backend (a 401 there would
  // bounce the page to sign-in, and real data has no place in the shots).
  // Registered first: Playwright tries the newest route first.
  await page.route((url) => /^(\/oauth)?\/(api|health|metrics)(\/|$)/.test(url.pathname), (r) =>
    r.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' }));
  await page.route('**/api/hypervisor/config', (r) => json(r, CONFIG));
  await page.route('**/api/hypervisor/threads', (r) => json(r, { threads: THREADS }));
  await page.route('**/api/hypervisor/threads/**', (r) => {
    const u = new URL(r.request().url());
    const m = u.pathname.match(/\/threads\/([^/]+)(\/.*)?$/);
    const id = m ? decodeURIComponent(m[1]) : '';
    const thread = THREADS.find((t) => t.id === id) || THREADS[0];
    if (m?.[2] === '/linked') {
      const items = LINKED[id] || [];
      return json(r, { thread_id: id, items, counts: {} });
    }
    if (m?.[2]) return json(r, {});
    return json(r, { thread, events: transcript(id), source: 'capture' });
  });
}

const VIEWPORTS = { desktop: { width: 1280, height: 800 }, phone: { width: 390, height: 844 } };
const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const [vp, viewport] of Object.entries(VIEWPORTS)) {
    const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: 'dark' });
    await ctx.addInitScript((skin) => {
      localStorage.setItem('kc.onboardingDone', 'true');
      if (skin) localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: 'dark', skin }));
    }, process.env.SKIN || '');
    const page = await ctx.newPage();
    await mockHv(page);
    for (const id of ['th-one', 'th-many']) {
      await page.goto(`${BASE}/hypervisor/${id}`, { waitUntil: 'domcontentloaded' });
      await page.waitForSelector('.hv-bchip', { timeout: 20000 });
      await page.waitForTimeout(1500);
      const chips = await page.locator('.hv-bchip').evaluateAll((els) => els.map((e) => e.textContent));
      console.log(`${vp} ${id}: ${chips.length} chips — ${chips.join(' | ')}`);
      await page.locator('.hv-bchip').first().scrollIntoViewIfNeeded();
      await page.waitForTimeout(300);
      await page.screenshot({ path: `${out}/build-chips-${id.slice(3)}-${vp}${TAG}.png` });
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
console.log(`Saved to ${out}`);
