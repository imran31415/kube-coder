#!/usr/bin/env node
/**
 * Visual QA for file links in the Hypervisor chat: a bare file name in a reply
 * (resolved from the chat's own Read step, or a search when the chat never
 * touched it), and show_file cards for a .md (previewable) and a .docx (not).
 * Mocks /api/hypervisor and /api/files so the transcript is deterministic.
 *
 * Usage: SHOT_BASE=http://127.0.0.1:3108 SHOT_TAG=after \
 *          node scripts/shoot-file-links.mjs [output-dir]
 *   SHOT_FIND=1 also shoots the Files page picker for `?find=README.md`.
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
mkdirSync(out, { recursive: true });

const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const TAG = process.env.SHOT_TAG || 'shot';
const VIEWPORT = { width: 1280, height: 720 };

const now = 1_752_300_000;
const CONFIG = {
  enabled: true,
  defaultAssistant: 'claude',
  workdir: '/home/dev',
  readOnly: false,
  assistants: [{ id: 'claude', label: 'Claude', default: true, model: 'opus' }],
};
const THREADS = [
  { id: 't1', title: 'Small-rooms note', assistant: 'claude', status: 'idle', created_at: now - 9000, updated_at: now - 600, workdir: '/home/dev' },
];

let seq = 0;
const ev = (o) => ({ seq: (seq += 1), ts: now + seq, ...o });
const EVENTS = [
  ev({ role: 'user', type: 'message', text: 'Make a copy of the note before the small-rooms change, then show me the note and my resume.' }),
  ev({ role: 'assistant', type: 'tool_call', tool_id: 'r1', tool: { name: 'Read', input: { file_path: '/home/dev/jobs/NOTE-v1.md' } } }),
  ev({ role: 'system', type: 'tool_result', tool_use_id: 'r1', text: '# Note v1\n…' }),
  ev({ role: 'assistant', type: 'tool_call', tool_id: 'b1', tool: { name: 'Bash', input: { command: 'cp /home/dev/jobs/NOTE-v1.md /home/dev/jobs/NOTE-v1-before-small-rooms.md' } } }),
  ev({ role: 'system', type: 'tool_result', tool_use_id: 'b1', text: '' }),
  ev({
    role: 'assistant',
    type: 'message',
    text:
      'Saved the copy as `NOTE-v1-before-small-rooms.md`, next to NOTE-v1.md. ' +
      'Your cover letter is in `cover-letter.docx`, and the resume is [here](resume.docx).',
  }),
  ev({ role: 'assistant', type: 'tool_call', tool_id: 's1', tool: { name: 'mcp__dashboard__show_file', input: { path: 'jobs/NOTE-v1-before-small-rooms.md' } } }),
  ev({ role: 'system', type: 'tool_result', tool_use_id: 's1', text: 'Rendering file' }),
  ev({ role: 'assistant', type: 'tool_call', tool_id: 's2', tool: { name: 'mcp__dashboard__show_file', input: { path: 'jobs/resume.docx' } } }),
  ev({ role: 'system', type: 'tool_result', tool_use_id: 's2', text: 'Rendering file' }),
];

const json = (body) => ({ contentType: 'application/json', body: JSON.stringify(body) });

async function mock(page) {
  await page.route('**/api/hypervisor/config', (r) => r.fulfill(json(CONFIG)));
  await page.route('**/api/hypervisor/threads', (r) => r.fulfill(json({ threads: THREADS })));
  await page.route('**/api/hypervisor/threads/**', (r) => r.fulfill(json({ thread: THREADS[0], events: EVENTS })));
  await page.route('**/api/files/**', (r) => {
    const url = new URL(r.request().url());
    const p = url.searchParams.get('path') || '';
    if (url.pathname.endsWith('/preview')) {
      if (p.endsWith('.md')) {
        return r.fulfill(json({
          kind: 'text', path: p, mime: 'text/markdown', size: 120, truncated: false,
          content: '# Note v1 (before small rooms)\n\n- Keep the main hall at 120 seats\n- Breakouts stay in rooms A and B\n',
        }));
      }
      return r.fulfill(json({ kind: 'binary', path: p, mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', size: 48213, reason: 'binary' }));
    }
    if (url.pathname.endsWith('/find')) {
      return r.fulfill(json({
        name: url.searchParams.get('name'),
        matches: [
          { path: 'kube-coder/README.md', kind: 'file', size: 9000, mtime: now },
          { path: 'jobs/README.md', kind: 'file', size: 300, mtime: now - 86400 * 3 },
          { path: 'Umi/comments/README.md', kind: 'file', size: 4000, mtime: now - 86400 * 40 },
        ],
        truncated: false,
      }));
    }
    if (url.pathname.endsWith('/list')) {
      return r.fulfill(json({ path: '', entries: [
        { name: 'jobs', kind: 'dir', size: 0, mtime: now },
        { name: 'kube-coder', kind: 'dir', size: 0, mtime: now },
        { name: 'Umi', kind: 'dir', size: 0, mtime: now },
      ], hidden_count: 12 }));
    }
    return r.fulfill(json({}));
  });
}

async function open(browser, path) {
  const ctx = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 1, colorScheme: 'dark' });
  await ctx.addInitScript(() => {
    localStorage.setItem('kc.onboardingDone', 'true');
    // Default skin, dark theme (the retro skin is its own review).
    localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: 'dark', skin: 'default', density: 'comfortable' }));
    localStorage.setItem('kc.hvSidebarCollapsed', '1');
  });
  const page = await ctx.newPage();
  await mock(page);
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded', timeout: 20000 });
  await page.evaluate((to) => {
    document.documentElement.setAttribute('data-theme', 'dark');
    window.history.pushState({}, '', to);
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, path);
  return { ctx, page };
}

const browser = await chromium.launch({ executablePath: chromiumPath(), args: ['--no-sandbox'] });
try {
  const { ctx, page } = await open(browser, '/hypervisor/t1');
  await page.waitForSelector('.hv-file', { timeout: 15000 });
  // Both cards past "Loading…".
  await page.waitForFunction(
    () => ![...document.querySelectorAll('.hv-file-msg')].some((e) => e.textContent.startsWith('Loading')),
    null,
    { timeout: 10000 },
  );
  await page.waitForTimeout(600);

  // (a) The reply that names the files.
  const prose = page.locator('.hv-prose').filter({ hasText: 'NOTE-v1-before-small-rooms.md' }).first();
  await prose.scrollIntoViewIfNeeded();
  const links = await page.evaluate(() =>
    [...document.querySelectorAll('.hv-prose a')].map((a) => `${a.textContent} -> ${a.getAttribute('href')}`));
  console.log(`[${TAG}] prose links:`, links);
  const box = await prose.boundingBox();
  await page.screenshot({
    path: `${out}/${TAG}-a-bare-name.png`,
    clip: { x: Math.max(0, box.x - 24), y: Math.max(0, box.y - 70), width: Math.min(VIEWPORT.width, box.width + 48), height: box.height + 100 },
  });

  // (b) Each file card, scrolled to the top of the transcript so the composer
  // never covers it.
  const cards = page.locator('.hv-file');
  for (const [i, label] of [[0, 'md'], [1, 'docx']]) {
    await page.evaluate((n) => {
      const t = document.querySelector('.hv-transcript');
      const card = document.querySelectorAll('.hv-file')[n];
      if (t && card) t.scrollTop += card.getBoundingClientRect().top - t.getBoundingClientRect().top - 16;
    }, i);
    await page.waitForTimeout(250);
    const b = await cards.nth(i).boundingBox();
    await page.screenshot({
      path: `${out}/${TAG}-b-file-card-${label}.png`,
      clip: { x: Math.max(0, b.x - 16), y: Math.max(0, b.y - 12), width: b.width + 32, height: Math.min(b.height + 24, 420) },
    });
  }
  await page.screenshot({ path: `${out}/${TAG}-chat-full.png` });
  await ctx.close();

  if (process.env.SHOT_FIND) {
    const f = await open(browser, '/files?find=README.md');
    await f.page.waitForSelector('.files-find-item', { timeout: 15000 });
    await f.page.waitForTimeout(300);
    await f.page.screenshot({ path: `${out}/${TAG}-c-files-find-picker.png` });
    await f.ctx.close();
  }
} finally {
  await browser.close();
}
console.log(`[${TAG}] wrote shots to ${out}`);
