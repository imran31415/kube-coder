#!/usr/bin/env node
/**
 * Visual QA for the chat composer: attachment lightbox (images and doc
 * previews: text, PDF, unsupported-type card), duplicate notice, auto-grow
 * and the expand toggle — on the Hypervisor chat (desktop + mobile)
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

// Doc fixtures for the (f)–(h) shots.
const NOTES_MD = [
  '# Multi-date selection — QA notes',
  '',
  'Scope: organizer flow, **Post Event → Dates**. Build `v1.90.2`.',
  '',
  '## Repro',
  '',
  '1. Open the date picker and pick three non-adjacent dates.',
  '2. Toggle the second date off, then on again.',
  '3. Check the summary card under the picker.',
  '',
  '## Expected',
  '',
  '- The earliest date stays the anchor.',
  '- The summary lists the remaining dates in order.',
  '- Headcount + bar credit carry over to every date.',
  '',
  '## Notes',
  '',
  '```ts',
  'const anchor = dates.reduce((a, b) => (a < b ? a : b));',
  "const rest = dates.filter((d) => d !== anchor).sort();",
  '```',
  '',
  'Markup stays literal in the preview: <script>alert("not run")</script>',
  '',
  ...Array.from({ length: 30 }, (_, i) => `- [${i % 3 ? 'x' : ' '}] Check ${i + 1}: co-hosted event ${i + 1} keeps its venue + headcount after re-selecting dates`),
].join('\n');
const BIG_LOG = Array.from(
  { length: 2600 },
  (_, i) => `2026-12-06T05:${String(Math.floor(i / 60) % 60).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}Z INFO  bidding.worker  event=${400 + (i % 17)} venue=${30 + (i % 9)} offer accepted in ${12 + (i % 40)}ms`,
).join('\n');

/** A real two-page PDF, printed by the browser itself. */
async function makePdf(browser) {
  const page = await browser.newPage();
  await page.setContent(`<body style="font:14px/1.5 system-ui;margin:48px;color:#111">
    <h1 style="margin:0 0 8px">Multi-date events — spec</h1>
    <p style="color:#555;margin:0 0 24px">Draft · 6 Dec 2026</p>
    <h2>1. Problem</h2><p>Organizers running a series post one event per date today. Venues bid on each separately and lose context between them.</p>
    <h2>2. Proposal</h2><p>One event with several dates. The earliest is the anchor; offers apply to the whole series unless a venue opts out of a date.</p>
    <table style="border-collapse:collapse;width:100%;margin:16px 0">
      ${['Date', 'Headcount', 'Bar credit'].map((h) => `<th style="text-align:left;border-bottom:2px solid #333;padding:6px">${h}</th>`).join('')}
      ${[['Fri 9 Jan', 120, '$1,800'], ['Fri 16 Jan', 110, '$1,650'], ['Fri 23 Jan', 140, '$2,100']].map((r) => `<tr>${r.map((c) => `<td style="border-bottom:1px solid #ccc;padding:6px">${c}</td>`).join('')}</tr>`).join('')}
    </table>
    <h2>3. Open questions</h2><ul><li>Partial acceptance across dates</li><li>Payout timing per date</li></ul>
    <div style="page-break-before:always"><h2>Appendix</h2><p>Mock screens and copy.</p></div>
  </body>`);
  const buf = await page.pdf({ format: 'A4', printBackground: true });
  await page.close();
  return buf;
}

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
  const docs = {
    md: { name: 'Example Multi-date Selection.md', mimeType: 'text/markdown', buffer: Buffer.from(NOTES_MD) },
    log: { name: 'bidding-worker.log', mimeType: 'text/plain', buffer: Buffer.from(BIG_LOG) },
    pdf: { name: 'multi-date-spec.pdf', mimeType: 'application/pdf', buffer: await makePdf(browser) },
    // Unsupported inline: an archive (random bytes, so it isn't text either).
    zip: { name: 'design-assets.zip', mimeType: 'application/zip', buffer: Buffer.from(Array.from({ length: 1_380_000 }, (_, i) => (i * 7919) % 256)) },
  };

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

    await runChat(page, vp, files, docs);
    await ctx.close();

    // (g) PDF, inline; and on phones also the no-inline-viewer fallback that
    // Chrome on Android gets (navigator.pdfViewerEnabled = false).
    await pdfShot(browser, vp, docs, `${out}/g-pdf-preview-${vp.tag}.png`, false);
    if (vp.isMobile) await pdfShot(browser, vp, docs, `${out}/g-pdf-fallback-mobile.png`, true);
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

/**
 * (g) in its own context at 1× DPR: headless Chromium's PDF viewer lays itself
 * out at half the box under 2× device-scale emulation (a plain <object> page
 * shows the same), which isn't what a real browser does.
 */
async function pdfShot(browser, vp, docs, path, noViewer) {
  const ctx = await browser.newContext({ viewport: vp.viewport, deviceScaleFactor: 1, isMobile: vp.isMobile, hasTouch: vp.isMobile, colorScheme: 'dark' });
  await ctx.addInitScript((noViewer) => {
    localStorage.setItem('kc.onboardingDone', 'true');
    localStorage.setItem('kc.theme', 'dark');
    if (noViewer) Object.defineProperty(Navigator.prototype, 'pdfViewerEnabled', { get: () => false, configurable: true });
  }, noViewer);
  const page = await openChat(ctx, 'dark');
  await page.setInputFiles('.hv-composer input[type=file]', [docs.md, docs.pdf, docs.zip]);
  await page.waitForFunction(() => document.querySelectorAll('.hv-attachment.is-ready').length === 3);
  await page.click(`button[aria-label="Preview ${docs.pdf.name}"]`);
  await page.waitForSelector(noViewer ? '.lightbox-info' : 'object.lightbox-pdf');
  await page.waitForTimeout(1500);
  await page.screenshot({ path });
  await ctx.close();
}

async function runChat(page, vp, files, docs) {
  const t = vp.tag;
  // (a) 15-line draft, auto-grown, with 4 images + a doc attached (the reported layout).
  await page.setInputFiles('.hv-composer input[type=file]', [
    ...files,
    docs.md,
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

  // (f)–(h) doc previews. Add the rest of the docs after the 4 images + .md so
  // the lightbox counter shows the mixed list.
  await page.setInputFiles('.hv-composer input[type=file]', [docs.pdf, docs.zip, docs.log]);
  await page.waitForFunction(() => document.querySelectorAll('.hv-attachment.is-ready').length === 8);
  await page.fill('.hv-composer-input', 'Here is the spec, the QA notes and the worker log.');

  const openDoc = async (name, ready) => {
    await page.click(`button[aria-label="Preview ${name}"]`);
    await page.waitForSelector(ready);
    await page.waitForTimeout(500);
  };
  const pillShot = async (path) => {
    await page.waitForTimeout(200);
    await page.screenshot({ path });
  };
  await pillShot(`${out}/f0-doc-pills-${t}.png`);

  // (f) markdown as plain text
  await openDoc(docs.md.name, '.lightbox-text-body:not([aria-busy="true"])');
  const scriptTags = await page.evaluate(() => document.querySelectorAll('.lightbox script').length);
  console.log(`  md preview: <script> elements inside the dialog = ${scriptTags}`);
  await page.screenshot({ path: `${out}/f-text-preview-${t}.png` });
  // …and the truncation notice on a 2,600-line log (→ moves on from the .md)
  await page.keyboard.press('Escape');
  await openDoc(docs.log.name, '.lightbox-doc-note');
  console.log(`  log notice: ${await page.textContent('.lightbox-doc-note')}`);
  await page.screenshot({ path: `${out}/f-text-truncated-${t}.png` });
  await page.keyboard.press('Escape');

  // (g) PDF: shot separately in pdfShot() at 1× DPR — see there.

  // (h) unsupported type
  await openDoc(docs.zip.name, '.lightbox-info');
  await page.screenshot({ path: `${out}/h-unsupported-card-${t}.png` });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  const focus = await page.evaluate(() => document.activeElement?.getAttribute('aria-label'));
  console.log(`  focus after closing the zip card: ${focus}`);
}
