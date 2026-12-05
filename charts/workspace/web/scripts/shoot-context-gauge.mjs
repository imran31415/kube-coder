#!/usr/bin/env node
/**
 * Screenshots for the context-window + prompt-cache gauge (#946): the
 * Hypervisor chat header (desktop + phone, dark + light, tap-open split) and
 * the Build detail bar. The /api facade is route-mocked; the gauge payloads
 * below were produced by the real derivation (charts/workspace/context_gauge.py)
 * so the numbers and the cold-cache text are exactly what the server sends.
 *
 * Usage: node scripts/shoot-context-gauge.mjs [output-dir]
 *   (dev server: python3 dev_server.py 7070, or SHOT_BASE=http://host:port)
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const now = 1_752_300_000;

// context_gauge.gauge() output: a warm 42% Opus chat, a Build whose cache went
// cold after a 42-minute idle gap at 81% context, and an unknown model.
const G = {"warm": {"model": "claude-opus-5-5", "unit": "turn", "at": 1100, "context": {"tokens": 421103, "window": 1000000, "pct": 42.1, "level": "ok", "warning": ""}, "cache": {"pct": 98.3, "prev_pct": 99.2, "cold": false, "cause": "", "cause_text": ""}, "split": {"input": 14, "cache_read": 414200, "cache_write": 7186, "output": 1240}}, "cold": {"model": "claude-opus-5-5", "unit": "call", "at": 2520, "context": {"tokens": 812000, "window": 1000000, "pct": 81.2, "level": "high", "warning": "Context filling up"}, "cache": {"pct": 4.1, "prev_pct": 99.5, "cold": true, "cause": "idle", "cause_text": "Idle 42 min since the previous call \u2014 the prompt cache likely expired"}, "split": {"input": 6, "cache_read": 33300, "cache_write": 778694, "output": 2310}}, "unknown": {"model": "deepseek-chat", "unit": "turn", "at": 5, "context": {"tokens": 31500, "window": null, "pct": null, "level": "", "warning": ""}, "cache": {"pct": 97.1, "prev_pct": null, "cold": false, "cause": "", "cause_text": ""}, "split": {"input": 900, "cache_read": 30600, "cache_write": 0, "output": 300}}};

const CONFIG = {
  enabled: true, defaultAssistant: 'claude', workdir: '/home/dev', readOnly: false, commands: [],
  assistants: [{ id: 'claude', label: 'Claude Code', default: true, models: ['default', 'opus', 'sonnet'] }],
};
const THREADS = [
  { id: 't1', title: 'Refactor the auth middleware', assistant: 'claude', model: 'opus', status: 'idle',
    created_at: now - 9000, updated_at: now - 600, context_gauge: G.warm },
];
const TASK = {
  task_id: 'b1', id: 'b1', name: 'Add a health check endpoint', prompt: 'Add /healthz and a regression test',
  status: 'completed', created_at: now - 4000, finished_at: now - 100, source: null, kind: 'claude',
  assistant: 'claude', workdir: '/home/dev/app', memory_injected: [], memory_injection_disabled: false,
  usage: { context_gauge: G.cold },
};

async function mock(page) {
  const json = (body) => (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/hypervisor/config', json(CONFIG));
  await page.route('**/api/hypervisor/threads', json({ threads: THREADS }));
  await page.route('**/api/hypervisor/threads/**', json({ thread: THREADS[0], events: [
    { seq: 1, ts: now - 700, role: 'user', type: 'message', text: 'Split the auth middleware into token + session layers.' },
    { seq: 2, ts: now - 600, role: 'assistant', type: 'message', text: 'Done — the token check now lives in auth/token.py and the session layer wraps it.' },
  ], source: 'capture' }));
  await page.route('**/api/claude/tasks', json({ tasks: [TASK] }));
  await page.route('**/api/claude/tasks/b1', json(TASK));
  await page.route('**/api/claude/tasks/b1/**', json({ output: '' }));
}

async function go(page, path, theme) {
  await page.addInitScript(() => localStorage.setItem('kc.onboardingDone', 'true'));
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded', timeout: 15000 });
  await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
  await page.evaluate((p) => { window.history.pushState({}, '', p); window.dispatchEvent(new PopStateEvent('popstate')); }, path);
  await page.waitForSelector('[data-testid="context-gauge"]', { timeout: 8000 });
  await page.waitForTimeout(400);
}

const browser = await chromium.launch({ executablePath: chromiumPath() });
try {
  for (const theme of ['dark', 'light']) {
    for (const [vp, size] of [['desktop', { width: 1280, height: 720 }], ['mobile', { width: 390, height: 844 }]]) {
      const ctx = await browser.newContext({ viewport: size, deviceScaleFactor: 2 });
      const page = await ctx.newPage();
      await mock(page);
      await go(page, '/hypervisor', theme);
      await page.click('[data-testid="context-gauge"]');
      await page.waitForTimeout(200);
      await page.screenshot({ path: `${out}/context-gauge-chat-${vp}-${theme}.png` });
      await ctx.close();
    }
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2 });
    const page = await ctx.newPage();
    await mock(page);
    await go(page, '/tasks/b1', theme);
    await page.click('[data-testid="context-gauge"]');
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${out}/context-gauge-build-desktop-${theme}.png` });
    await ctx.close();
  }
} finally {
  await browser.close();
}
console.log('wrote', out);
