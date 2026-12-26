#!/usr/bin/env node
/**
 * Screenshots of the provider sign-in card (#1142): in a chat turn, at the top
 * of a Build, as badges + one toast on the Builds list, and the in-place
 * Claude sign-in dialog. Desktop and phone, Slate dark/light and Retro.
 *
 * Zero backend: the built SPA in dist/ is served from the route handler and
 * every /api call is mocked, so nothing here reads this workspace's chats,
 * Builds or keys.
 *
 * Usage: yarn build && node scripts/shoot-provider-auth.mjs [output-dir]
 */
import { chromium } from 'playwright-core';
import { mkdirSync, readFileSync, existsSync } from 'node:fs';
import { resolve, join, extname } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/tmp/kc-provider-auth');
mkdirSync(out, { recursive: true });
const DIST = resolve(new URL('..', import.meta.url).pathname, 'dist');
const BASE = 'http://kc.test';
const now = 1_798_300_000;

const CLAUDE = {
  provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings', connect: 'claude',
  key_var: 'ANTHROPIC_API_KEY', help: 'Connect Claude below using a subscription, or save an Anthropic API key.',
};
const CODEX = {
  provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal',
  command: 'codex login --device-auth',
  help: 'Open the workspace terminal and run codex login --device-auth to connect your ChatGPT account, or use codex login --with-api-key to configure an OpenAI API key through stdin.',
  at: now - 60,
};

const THREAD = { id: 'c1', title: 'Add rate limiting to the API', assistant: 'claude', status: 'idle', persona: '', project_id: '', workdir: '/home/dev/app', created_at: now - 900, updated_at: now - 30 };
const EVENTS = [
  { seq: 1, ts: now - 60, role: 'user', type: 'message', text: 'Add rate limiting to the public API and write tests for it.' },
  { seq: 2, ts: now - 50, role: 'system', type: 'error', auth_required: true, auth: CLAUDE,
    text: "Claude isn't connected yet, so this build can't run." },
];

const task = (id, prompt, status, extra = {}) => ({
  task_id: id, name: null, prompt, status, created_at: now - 1200, finished_at: null, source: 'dashboard',
  kind: 'claude', assistant: 'claude', workdir: '/home/dev/app', last_activity_at: now - 40, ...extra,
});
const TASKS = [
  task('b1', 'Fix the flaky login test', 'waiting-for-input', { waiting_reason: 'idle', auth_required: { ...CLAUDE, at: now - 40 } }),
  task('b2', 'Upgrade the chart to Helm 3.15', 'waiting-for-input', { waiting_reason: 'idle', auth_required: { ...CLAUDE, at: now - 35 } }),
  task('b3', 'Write the release notes', 'error', { auth_required: { ...CLAUDE, at: now - 30 }, finished_at: now - 30 }),
  task('b4', 'Port the CLI to Go', 'waiting-for-input', { assistant: 'codex', waiting_reason: 'idle', auth_required: CODEX }),
  task('b5', 'Refactor the settings page', 'running'),
];

const MIME = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.html': 'text/html', '.woff2': 'font/woff2', '.png': 'image/png' };

function api(path) {
  if (path.includes('/api/hypervisor/config')) {
    return { enabled: true, defaultAssistant: 'claude', workdir: '/home/dev', readOnly: false,
      assistants: [{ id: 'claude', label: 'Claude Code' }, { id: 'codex', label: 'Codex' }] };
  }
  if (path.endsWith('/board-requests')) return { requests: [] };
  if (/\/api\/hypervisor\/threads\/[^/?]+/.test(path)) return { thread: THREAD, events: EVENTS, source: 'capture' };
  if (path.includes('/api/hypervisor/threads')) return { threads: [THREAD] };
  if (path.includes('/api/subscriptions')) return { subscriptions: { claude: { logged_in: true, expired: true, refreshable: false }, codex: { logged_in: false } }, claude_ready: false };
  if (path.includes('/api/provider-keys')) return { providers: {} };
  const m = path.match(/\/api\/claude\/tasks\/([^/?]+)$/);
  if (m) return TASKS.find((t) => t.task_id === m[1]) ?? {};
  if (path.includes('/api/claude/tasks')) return { tasks: TASKS };
  if (path.includes('/api/mode')) return { readOnly: false, authed: true, authMode: 'basic' };
  return {};
}

async function wire(page, { theme, skin }) {
  await page.route('**/*', (r) => {
    const url = new URL(r.request().url());
    if (url.host !== 'kc.test') return r.abort();
    if (url.pathname.includes('/api/events')) return r.fulfill({ contentType: 'text/event-stream', body: 'event: ready\ndata: {}\n\n' });
    if (url.pathname.includes('/api/')) return r.fulfill({ contentType: 'application/json', body: JSON.stringify(api(url.pathname)) });
    if (url.pathname.includes('/terminal/')) return r.fulfill({ contentType: 'text/html', body: '<body style="background:#111;color:#ccc;font:13px monospace;padding:12px">❯ Not logged in · Please run /login</body>' });
    const file = url.pathname.startsWith('/next/') ? join(DIST, url.pathname.slice('/next/'.length)) : null;
    if (file && existsSync(file)) return r.fulfill({ contentType: MIME[extname(file)] ?? 'application/octet-stream', body: readFileSync(file) });
    return r.fulfill({ contentType: 'text/html', body: readFileSync(join(DIST, 'index.html')) });
  });
  await page.addInitScript(`Date.now = () => ${(now + 5) * 1000};`);
  await page.addInitScript(([t, s]) => {
    localStorage.setItem('kc.onboardingDone', 'true');
    localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: t, density: 'comfortable', skin: s }));
  }, [theme, skin]);
}

const DESKTOP = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };
const LOOKS = [
  { tag: 'slate-dark', theme: 'dark', skin: 'default' },
  { tag: 'slate-light', theme: 'light', skin: 'default' },
  { tag: 'retro', theme: 'light', skin: 'retro' },
];

const shots = [];
for (const look of LOOKS) {
  shots.push({ name: `chat-desktop-${look.tag}`, path: '/hypervisor/c1', viewport: DESKTOP, look, wait: 'text=Sign in to Claude' });
  shots.push({ name: `build-desktop-${look.tag}`, path: '/tasks/b4', viewport: DESKTOP, look, wait: 'text=codex login --device-auth' });
}
const dark = LOOKS[0];
shots.push({ name: 'chat-phone-slate-dark', path: '/hypervisor/c1', viewport: PHONE, look: dark, wait: 'text=Sign in to Claude' });
shots.push({ name: 'build-phone-slate-dark', path: '/tasks/b1', viewport: PHONE, look: dark, wait: 'text=Sign in to Claude' });
shots.push({ name: 'chat-phone-retro', path: '/hypervisor/c1', viewport: PHONE, look: LOOKS[2], wait: 'text=Sign in to Claude' });
shots.push({ name: 'build-list-desktop-slate-dark', path: '/tasks', viewport: DESKTOP, look: dark, wait: '.pac-badge' });
shots.push({ name: 'chat-signin-dialog-desktop-slate-dark', path: '/hypervisor/c1', viewport: DESKTOP, look: dark, wait: 'text=Sign in to Claude',
  act: async (p) => { await p.getByRole('button', { name: 'Sign in to Claude' }).first().click(); await p.waitForSelector('[role=dialog]'); } });
shots.push({ name: 'chat-retry-desktop-slate-dark', path: '/hypervisor/c1', viewport: DESKTOP, look: dark, wait: 'text=Sign in to Claude',
  act: async (p) => { await p.getByRole('button', { name: "I've signed in" }).first().click(); await p.waitForSelector('text=Retry message'); } });

const browser = await chromium.launch({ executablePath: chromiumPath() });
for (const s of shots) {
  const ctx = await browser.newContext({ viewport: s.viewport, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await wire(page, s.look);
  await page.goto(`${BASE}${s.path}`, { waitUntil: 'load' });
  try {
    await page.waitForSelector(s.wait, { timeout: 10000 });
    if (s.act) await s.act(page);
    await page.waitForTimeout(400);
  } catch (e) {
    console.error(`${s.name}: ${e.message.split('\n')[0]}`);
  }
  await page.screenshot({ path: join(out, `${s.name}.png`) });
  console.log(join(out, `${s.name}.png`));
  await ctx.close();
}
await browser.close();
