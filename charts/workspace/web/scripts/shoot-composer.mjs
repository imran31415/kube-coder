#!/usr/bin/env node
/**
 * Visual QA for the chat composer: attachment lightbox, duplicate notice,
 * auto-grow and the expand toggle — on the Hypervisor chat (desktop + mobile)
 * and the Builds "Send message" tab. Everything the page fetches for these
 * surfaces is mocked (hypervisor facade, uploads, the task), so nothing is
 * sent anywhere and no file is written.

 *
 * Usage: SHOT_BASE=http://127.0.0.1:$PORT node scripts/shoot-composer.mjs [output-dir]
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/kube-coder-shots/composer-preview');
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const now = 1_752_300_000;

const CONFIG = {
  enabled: true,
  defaultAssistant: 'claude',
  workdir: '/home/dev',
  readOnly: false,
  assistants: [{ id: 'claude', label: 'Claude Code', default: true, ready: true }],
};
const THREAD = { id: 't1', title: 'Multi-date selection fixes', assistant: 'claude', status: 'idle', created_at: now - 900, updated_at: now - 60 };
const EVENTS = [];
for (let i = 0; i < 6; i++) {
  EVENTS.push({ seq: 2 * i + 1, ts: now - 800 + i * 60, role: 'user', type: 'message', text: `Question ${i + 1}: can you check the date picker behaviour on the organizer flow?` });
  EVENTS.push({ seq: 2 * i + 2, ts: now - 790 + i * 60, role: 'assistant', type: 'message', text: `Answer ${i + 1}. I looked at the picker — the multi-date selection keeps the earliest date as the anchor, and the summary card lists the rest. Nothing to change here.` });
}

const DRAFT = Array.from({ length: 15 }, (_, i) =>
  i === 0
    ? 'Here is the batch of fixes for the multi-date event flow:'
    : `${i}. Fix item ${i} — the organizer sees the right headcount and bar credit for co-hosted events.`,
).join('\n');

async function mock(page) {
  const json = (body) => ({ contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/hypervisor/config', (r) => r.fulfill(json(CONFIG)));
  await page.route('**/api/hypervisor/threads', (r) => r.fulfill(json({ threads: [THREAD] })));
  await page.route('**/api/hypervisor/threads/**', (r) => r.fulfill(json({ thread: THREAD, events: EVENTS, status: 'idle' })));
  // Registered later, so it wins for this path (Playwright matches newest first).
  await page.route('**/board-requests**', (r) => r.fulfill(json({ requests: [] })));
  let n = 0;
  await page.route('**/api/files/upload**', (r) =>
    r.fulfill(json({ ok: true, path: `x/pasted-${++n}.png`, absolute_path: `/home/dev/.claude-tasks/hypervisor/attachments/pasted-${n}.png`, size: 1 })),
  );
}

/** Four distinct fake "screenshots" (real PNGs) rendered by the browser itself. */
async function makeShots(browser) {
  const page = await browser.newPage({ viewport: { width: 960, height: 600 } });
  const colors = ['#1f6feb', '#8957e5', '#d29922', '#2ea043'];
  const bufs = [];
  for (let i = 0; i < 4; i++) {
    await page.setContent(`<body style="margin:0;font:28px system-ui;background:#0d1117;color:#e6edf3">
      <div style="height:64px;background:${colors[i]};display:flex;align-items:center;padding:0 24px">Organizer app — screen ${i + 1}</div>
      <div style="padding:24px;display:grid;grid-template-columns:1fr 1fr;gap:16px">
        ${Array.from({ length: 6 }, (_, k) => `<div style="height:120px;border-radius:12px;background:#161b22;border:1px solid #30363d;padding:16px">Card ${k + 1}<div style="margin-top:12px;height:10px;width:${40 + k * 9}%;background:${colors[i]};border-radius:5px"></div></div>`).join('')}
      </div></body>`);
    bufs.push(await page.screenshot());
  }
  await page.close();
  return bufs;
}

async function openChat(ctx, theme) {
  const page = await ctx.newPage();
  await mock(page);
  await page.goto(`${BASE}/`, { waitUntil: 'networkidle', timeout: 20000 });
  await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
  await page.evaluate(() => {
    window.history.pushState({}, '', '/hypervisor');
    window.dispatchEvent(new PopStateEvent('popstate'));
  });
  await page.waitForSelector('.hv-composer', { timeout: 10000 });
  await page.click('.hv-thread-open').catch(() => {});
  await page.waitForSelector('.hv-transcript-flow', { timeout: 10000 }).catch(() => {});
  await page.waitForTimeout(400);
  return page;
}

async function report(page, label) {
  const m = await page.evaluate(() => {
    const ta = document.querySelector('.hv-composer-input, .mc-input');
    const t = document.querySelector('.hv-transcript');
    return {
      textarea: ta?.offsetHeight,
      pane: document.querySelector('.hv-chat, .mc')?.clientHeight,
      transcriptFromBottom: t ? Math.round(t.scrollHeight - t.scrollTop - t.clientHeight) : null,
    };
  });
  console.log(`  ${label}: ${JSON.stringify(m)}`);
}

const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  const shots = await makeShots(browser);
  const files = shots.map((buffer, i) => ({ name: `screenshot-${i + 1}.png`, mimeType: 'image/png', buffer }));

  const viewports = [
    { tag: 'desktop', viewport: { width: 1146, height: 1100 }, isMobile: false },
    { tag: 'mobile', viewport: { width: 390, height: 844 }, isMobile: true },
  ];
  for (const vp of viewports) {
    const theme = 'dark';
    const ctx = await browser.newContext({ viewport: vp.viewport, deviceScaleFactor: 2, isMobile: vp.isMobile, hasTouch: vp.isMobile, colorScheme: theme });
    await ctx.addInitScript(() => {
      localStorage.setItem('kc.onboardingDone', 'true');
      localStorage.setItem('kc.theme', 'dark');
    });
    const page = await openChat(ctx, theme);
    console.log(`[${vp.tag}]`);

    await runChat(page, vp, files);
    await ctx.close();
  }

  // Builds "Send message" tab, with a mocked running task.
  {
    const ctx = await browser.newContext({ viewport: { width: 1146, height: 900 }, deviceScaleFactor: 2, colorScheme: 'dark' });
    await ctx.addInitScript(() => localStorage.setItem('kc.onboardingDone', 'true'));
    const page = await ctx.newPage();
    await mock(page);
    const TASK = { task_id: 'demo-task', id: 'demo-task', name: 'Demo build', status: 'running', prompt: 'Fix the date picker', created_at: now - 600, updated_at: now - 30, workdir: '/home/dev', assistant: 'claude' };
    await page.route('**/api/claude/tasks', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ tasks: [TASK] }) }));
    await page.route('**/api/claude/tasks/demo-task**', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...TASK, output: '' }) }));
    await page.route('**/prepare-terminal', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' }));
    await page.route('**/terminal/**', (r) => r.fulfill({ status: 200, contentType: 'text/html', body: '<html><body style="background:#0b0f14;color:#9aa;font:13px monospace;padding:12px">$ claude — live session (mocked)</body></html>' }));
    await page.goto(`${BASE}/`, { waitUntil: 'networkidle', timeout: 20000 });
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
    await page.evaluate(() => {
      window.history.pushState({}, '', '/tasks/demo-task');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    try {
      await page.getByText('Send message', { exact: true }).first().click({ timeout: 10000 });
      await page.waitForSelector('.mc-composer', { timeout: 10000 });
      console.log('[builds]');
      await page.setInputFiles('.mc-file-input', files.slice(0, 2));
      await page.waitForSelector('.mc-chip--ready');
      await page.fill('.mc-input', DRAFT);
      await page.waitForTimeout(400);
      await report(page, 'builds auto-grown');
      await page.screenshot({ path: `${out}/e-builds-autogrow-desktop.png` });
      await page.click('.composer-expand-btn');
      await page.waitForTimeout(500);
      await report(page, 'builds expanded');
      await page.screenshot({ path: `${out}/e-builds-expanded-desktop.png` });
      await page.click('.mc-chip-preview');
      await page.waitForSelector('.lightbox-img');
      await page.waitForTimeout(300);
      await page.screenshot({ path: `${out}/e-builds-lightbox-desktop.png` });
    } catch (e) {
      console.log(`  builds tab skipped: ${e.message.split('\n')[0]}`);
      await page.screenshot({ path: `${out}/e-builds-debug.png` });
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
console.log(`\nSaved to ${out}`);

async function runChat(page, vp, files) {
  const t = vp.tag;
  // (a) 15-line draft, auto-grown, with 4 images + a doc attached (the reported layout).
  await page.setInputFiles('.hv-composer input[type=file]', [
    ...files,
    { name: 'Example Multi-date Selection.md', mimeType: 'text/markdown', buffer: Buffer.from('# notes') },
  ]);
  await page.waitForFunction(() => document.querySelectorAll('.hv-attachment.is-ready').length === 5);
  await page.fill('.hv-composer-input', DRAFT);
  await page.waitForTimeout(400);
  await report(page, 'auto-grown 15 lines');
  await page.screenshot({ path: `${out}/a-autogrow-15-lines-${t}.png` });

  // (b) expanded
  await page.click('.composer-expand-btn');
  await page.waitForTimeout(500);
  await report(page, 'expanded');
  await page.screenshot({ path: `${out}/b-expanded-${t}.png` });
  await page.click('.composer-expand-btn');
  await page.waitForTimeout(500);
  await report(page, 'collapsed again');

  // (c) lightbox over the 4 attachments, on the second image
  await page.click('.hv-attachment-preview >> nth=1');
  await page.waitForSelector('.lightbox-img');
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${out}/c-lightbox-${t}.png` });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  const focusBack = await page.evaluate(() => document.activeElement?.getAttribute('aria-label'));
  console.log(`  focus after Esc: ${focusBack}`);

  // (d) duplicate notice — re-attach screenshot 1
  await page.setInputFiles('.hv-composer input[type=file]', [{ ...files[0], name: 'image.png' }]);
  await page.waitForSelector('.toast', { timeout: 5000 });
  await page.waitForTimeout(200);
  const count = await page.evaluate(() => document.querySelectorAll('.hv-attachment').length);
  console.log(`  attachments after duplicate paste: ${count}`);
  await page.screenshot({ path: `${out}/d-duplicate-notice-${t}.png` });
}
