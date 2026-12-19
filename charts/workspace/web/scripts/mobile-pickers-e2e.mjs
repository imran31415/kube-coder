/**
 * Phone picker regression check (#904 regressed #819): on a 390×844 phone the
 * Chat settings pickers must open ON SCREEN, right under their trigger, and a
 * tap on an option must stick — in WebKit (Safari) and Chromium (Chrome), and
 * again with the viewport shrunk by 300px the way the Android keyboard does.
 *
 * Unit tests run in happy-dom, which does no layout, so they could not see the
 * list land 422px below the screen; this measures it in real engines.
 *
 * Self-contained by default: serves the built SPA (yarn build → dist/) from a
 * throwaway static server and answers /api with fixtures, so it needs no
 * workspace. `--live <origin>` instead proxies every GET to a running
 * dashboard (with $KC_API_TOKEN as a Bearer token) and REFUSES every other
 * method, so it can be pointed at real data without creating anything.
 *
 * Usage (from charts/workspace/web, after `yarn build`):
 *   node scripts/mobile-pickers-e2e.mjs [--browsers chromium,webkit]
 *        [--shots <dir>] [--live http://localhost:6080]
 * Exits non-zero on any failed check. Browsers come from `playwright install
 * chromium webkit`; $KC_PLAYWRIGHT_MODULE may point at another playwright
 * package whose browsers are already installed.
 */
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dist = path.join(web, 'dist');
const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : fallback;
};
const browsers = opt('--browsers', 'chromium,webkit').split(',').map((s) => s.trim()).filter(Boolean);
const shots = opt('--shots', '');
const live = opt('--live', '');
const pw = await import(
  process.env.KC_PLAYWRIGHT_MODULE ? pathToFileURL(process.env.KC_PLAYWRIGHT_MODULE).href : 'playwright'
);

if (!existsSync(path.join(dist, 'index.html'))) {
  console.error('dist/ is missing — run `yarn build` first.');
  process.exit(2);
}

const PHONE = { width: 390, height: 844 };
const KEYBOARD = 300; // what an Android keyboard takes off the layout viewport
const UA = {
  webkit:
    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1',
  chromium:
    'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
};

// ── Fixtures (self-contained mode) ────────────────────────────────────────
const MODELS = ['default', 'opus', 'sonnet', 'haiku', 'claude-fable-5'];
const CONFIG = {
  enabled: true,
  defaultAssistant: 'claude',
  workdir: '/home/dev',
  readOnly: false,
  assistants: [
    {
      id: 'claude', label: 'Claude Code', default: true, models: MODELS,
      efforts: ['low', 'medium', 'high', 'xhigh', 'max'], effort: 'high',
    },
    { id: 'codex', label: 'Codex', models: ['gpt-5.2'] },
  ],
  models: MODELS,
};
const PROJECTS = [
  'umi', 'kube-coder', 'sales-automation', 'Pool Hall', 'smush', 'notes',
  'LibreFang', 'Nagme', 'strix', 'Board Processor', 'Mission Control', 'docs',
].map((n, i) => ({
  id: n.toLowerCase().replace(/\s+/g, '-'), name: n, status: 'active', workdirs: [`/home/dev/${n.toLowerCase().replace(/\s+/g, '-')}`],
  repo: '', memory_namespace: '', north_star: '', last_seen_at: null, created_at: 1, updated_at: 1 + i,
}));
const DIRS = ['/home/dev', '/home/dev/umi', '/home/dev/kube-coder', '/home/dev/notes'].map((p) => ({
  path: p, label: p.split('/').pop(), is_git_repo: p !== '/home/dev',
}));
const NOW = Math.floor(Date.now() / 1000);
const THREADS = [
  { id: 't1', title: 'Recurring events: phase 2', assistant: 'claude', model: 'opus', effort: 'high', status: 'idle', created_at: NOW - 600, updated_at: NOW - 60, project_id: 'umi', workdir: '/home/dev' },
  { id: 't2', title: 'Fix the deploy gate', assistant: 'claude', model: 'default', effort: 'high', status: 'idle', created_at: NOW - 7200, updated_at: NOW - 3600, project_id: 'kube-coder', workdir: '/home/dev' },
  { id: 't3', title: 'Weekly sales report', assistant: 'claude', model: 'claude-fable-5', effort: 'high', status: 'idle', created_at: NOW - 90000, updated_at: NOW - 86000, project_id: 'sales-automation', workdir: '/home/dev' },
];

function fixtureFor(url) {
  const p = new URL(url).pathname;
  if (p.endsWith('/api/hypervisor/config')) return CONFIG;
  if (/\/api\/hypervisor\/threads\/[^/]+\/events/.test(p)) return { events: [], status: 'idle' };
  if (/\/api\/hypervisor\/threads\/?$/.test(p)) return { threads: THREADS };
  if (/\/api\/projects\/?$/.test(p)) return { projects: PROJECTS };
  if (p.includes('/api/workspace/dirs')) return { dirs: DIRS };
  return {};
}

// ── Static server for dist/ (SPA fallback; assets live under /next/) ──────
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.png': 'image/png', '.json': 'application/json', '.woff2': 'font/woff2', '.webmanifest': 'application/manifest+json' };
const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x');
  let rel = url.pathname.startsWith('/next/') ? url.pathname.slice('/next/'.length) : '';
  let file = rel ? path.join(dist, rel) : '';
  if (!file || !file.startsWith(dist) || !existsSync(file) || file === dist) file = path.join(dist, 'index.html');
  try {
    const body = await readFile(file);
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(body);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const origin = `http://127.0.0.1:${server.address().port}`;

// ── Checks ────────────────────────────────────────────────────────────────
const failures = [];
const results = [];
function check(ok, label, detail) {
  results.push({ ok, label, detail });
  console.log(`${ok ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`);
  if (!ok) failures.push(label);
}

async function route(page) {
  const token = process.env.KC_API_TOKEN || '';
  await page.route(/\/(api|health|metrics)(\/|$|\?)/, async (r) => {
    const req = r.request();
    if (live) {
      // Read-only against a real workspace: never create a chat or a Build.
      // An abort reads as a network error, which the SPA treats as an expired
      // session and bounces to sign-in; a 403 is just a refused write.
      if (req.method() !== 'GET' && req.method() !== 'HEAD') {
        return r.fulfill({ status: 403, contentType: 'application/json', body: '{"error":"read-only run: write blocked"}' });
      }
      const u = new URL(req.url());
      const resp = await r.fetch({ url: live + u.pathname + u.search, headers: { ...req.headers(), authorization: `Bearer ${token}` } });
      return r.fulfill({ response: resp });
    }
    if (req.method() !== 'GET' && req.method() !== 'HEAD') return r.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    return r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(fixtureFor(req.url())) });
  });
}

/** Geometry of the open list relative to its trigger and the visible screen. */
async function measure(page, triggerLabel) {
  return page.evaluate((label) => {
    const trigger = document.querySelector(`[aria-label="${label}"]`);
    const list = document.querySelector(`[role="listbox"][aria-label="${label}"]`);
    if (!trigger || !list) return null;
    const pop = list.closest('.ss-pop') || list;
    const t = trigger.getBoundingClientRect();
    const p = pop.getBoundingClientRect();
    const first = list.querySelector('[role="option"]')?.getBoundingClientRect();
    const vh = window.visualViewport ? window.visualViewport.height : window.innerHeight;
    return { triggerBottom: t.bottom, listTop: p.top, listBottom: p.bottom, firstOptionBottom: first ? first.bottom : null, vh };
  }, triggerLabel);
}

async function snap(page, name) {
  if (!shots) return;
  await mkdir(shots, { recursive: true });
  await page.screenshot({ path: path.join(shots, `${name}.png`) });
}

/**
 * A bare /hypervisor reopens the last chat. Picks are made in the NEW chat
 * state, where they only move browser-side defaults — nothing is written, which
 * is what lets --live run against real data.
 */
async function newChat(page) {
  await page.evaluate(() => {
    window.history.pushState({}, '', '/hypervisor');
    window.dispatchEvent(new PopStateEvent('popstate'));
  });
  await page.waitForTimeout(500);
}

async function openSettings(page) {
  await page.getByRole('button', { name: 'Chat settings' }).first().tap();
  await page.locator('.sheet.sheet-open').waitFor();
  await page.waitForTimeout(400); // slide-up transition
}

async function closeSettings(page) {
  await page.locator('.sheet.sheet-open').getByRole('button', { name: 'Close' }).first().tap();
  await page.waitForTimeout(350);
}

/**
 * On a phone the sheet shows the common choices as one-tap chips / rows, with
 * the full list behind "More…" (`data-reveals` names the picker it opens).
 * The picker's current value is then read from the pressed chip or row.
 */
const GROUP = { 'Chat model': 'Recent models', 'Project for this chat': 'Recent projects' };
const LABEL = '.hv-run-chip-label, .hv-run-row-label';
/** A chip's accessible name (the full model id) or a row's label text. */
async function nameOf(el) {
  return (await el.getAttribute('aria-label')) ?? (await el.locator(LABEL).textContent())?.trim();
}

async function currentValue(page, label) {
  const pressed = page.locator(`[role="group"][aria-label="${GROUP[label]}"] [aria-pressed="true"]`);
  if (await pressed.count()) return nameOf(pressed.first());
  const trigger = page.locator(`[aria-label="${label}"]`);
  if (await trigger.count()) return (await trigger.first().locator('.ss-value').textContent())?.trim();
  return '';
}

/** One tap on a chip/row that is not the current value must make it current. */
async function tapShortcut(page, engine, label, scenario) {
  const group = page.locator(`[role="group"][aria-label="${GROUP[label]}"]`);
  if (!(await group.count())) return;
  const target = group.locator('[aria-pressed="false"]').first();
  if (!(await target.count())) return;
  const want = await nameOf(target);
  await target.scrollIntoViewIfNeeded();
  await target.tap();
  await page.waitForTimeout(250);
  const now = await currentValue(page, label);
  check(now === want, `${engine} ${scenario}: one tap on "${want}" in ${GROUP[label]} selects it`, `now "${now}"`);
}

/**
 * Open a picker (via its "More…" reveal when there is one), check where its
 * list landed, tap the 2nd option (the 3rd if the 2nd is already current) and
 * check it is now the current value. `label` is the trigger's aria-label.
 */
async function pickSecond(page, engine, label, scenario) {
  const before = await currentValue(page, label);
  const reveal = page.locator(`[data-reveals="${label}"]`);
  if (await reveal.count()) {
    await reveal.first().scrollIntoViewIfNeeded();
    await reveal.first().tap();
  } else {
    const trigger = page.locator(`[aria-label="${label}"]`).first();
    await trigger.scrollIntoViewIfNeeded();
    await trigger.tap();
  }
  await page.waitForTimeout(300);
  const m = await measure(page, label);
  check(!!m, `${engine} ${scenario}: ${label} list opens`);
  if (!m) return;
  const gap = m.listTop - m.triggerBottom;
  check(gap >= 0 && gap <= 8, `${engine} ${scenario}: ${label} list top within 8px of trigger bottom`, `gap ${gap.toFixed(1)}px`);
  check(m.listTop >= 0 && m.listTop < m.vh && m.firstOptionBottom !== null && m.firstOptionBottom <= m.vh,
    `${engine} ${scenario}: ${label} list inside the visible viewport`, `top ${m.listTop.toFixed(0)} / first option bottom ${m.firstOptionBottom?.toFixed(0)} / viewport ${m.vh.toFixed(0)}`);
  check(!(await page.evaluate(() => document.activeElement?.tagName === 'INPUT')),
    `${engine} ${scenario}: ${label} opening does not focus a text box (no keyboard)`);
  await snap(page, `${engine}-${scenario}-${label.replace(/\W+/g, '-').toLowerCase()}-open`);
  // Android keyboard: the layout viewport shrinks while the list is open.
  if (scenario === 'phone') {
    const vp = page.viewportSize();
    await page.setViewportSize({ width: vp.width, height: vp.height - KEYBOARD });
    await page.waitForTimeout(300);
    check(!!(await measure(page, label)), `${engine} ${scenario}: ${label} list survives a keyboard-sized resize`);
    await page.setViewportSize(vp);
    await page.waitForTimeout(300);
  }
  const options = page.locator(`[role="listbox"][aria-label="${label}"] [role="option"]`);
  let pick = options.nth(1);
  if ((await pick.getAttribute('aria-selected')) === 'true') pick = options.nth(2);
  const want = (await pick.locator('.ss-opt-label').textContent())?.trim();
  await pick.scrollIntoViewIfNeeded();
  await pick.tap();
  await page.waitForTimeout(300);
  const after = await currentValue(page, label);
  check(!!after && after !== before && after === want,
    `${engine} ${scenario}: tapping the 2nd ${label} option sticks`, `"${before}" → "${after}"`);
  check((await page.locator(`[role="listbox"][aria-label="${label}"]`).count()) === 0,
    `${engine} ${scenario}: ${label} list closes after the pick`);
}

async function runEngine(engine) {
  const type = pw[engine];
  const launchOpts = { headless: true };
  if (engine === 'chromium' && process.env.KC_CHROMIUM) launchOpts.executablePath = process.env.KC_CHROMIUM;
  const browser = await type.launch(launchOpts);
  try {
    for (const scenario of ['phone', 'keyboard']) {
      const viewport = scenario === 'phone' ? PHONE : { width: PHONE.width, height: PHONE.height - KEYBOARD };
      const ctx = await browser.newContext({
        viewport, deviceScaleFactor: 3, isMobile: true, hasTouch: true,
        userAgent: UA[engine], colorScheme: 'dark',
      });
      await ctx.addInitScript(() => {
        localStorage.setItem('kc.onboardingDone', 'true');
        localStorage.setItem('kc.theme', 'dark');
      });
      const page = await ctx.newPage();
      await route(page);
      await page.goto(`${origin}/hypervisor`, { waitUntil: 'domcontentloaded' });
      await page.locator('.hv-topbar').waitFor({ timeout: 15000 });
      await page.waitForTimeout(800);
      await newChat(page);
      await openSettings(page);
      await snap(page, `${engine}-${scenario}-settings`);
      await pickSecond(page, engine, 'Chat model', scenario);
      await tapShortcut(page, engine, 'Chat model', scenario);
      await pickSecond(page, engine, 'Project for this chat', scenario);
      await tapShortcut(page, engine, 'Project for this chat', scenario);
      await closeSettings(page);
      await ctx.close();
    }
  } finally {
    await browser.close();
  }
}

try {
  for (const engine of browsers) {
    try {
      await runEngine(engine);
    } catch (e) {
      check(false, `${engine}: run completed`, String(e?.message || e).split('\n')[0]);
    }
  }
} finally {
  server.close();
}
console.log(`\n${results.length - failures.length}/${results.length} checks passed`);
process.exit(failures.length ? 1 : 0);
