#!/usr/bin/env node
/**
 * Default vs Retro skin screenshots (#1119) on the main routes, at desktop,
 * tablet and phone sizes, against the README's mock workspace (so no real
 * workspace data leaks into a screenshot).
 *
 *   yarn --cwd charts/workspace/web build
 *   python3 charts/workspace/web/dev_server.py 7070 &
 *   node charts/workspace/web/scripts/shoot-skins.mjs /tmp/skins
 *
 * Writes `<skin>-<route>-<w>x<h>.png` and `report.json`. The report lists, per
 * shot, any horizontal overflow and — on phones — every visible bottom-nav or
 * topbar control shorter than 44px. It exits non-zero on any overflow, or on a
 * short Retro target, so it doubles as a layout check.
 *
 * Env: SHOT_BASE (default http://127.0.0.1:7070), SKINS=default,retro,
 * ONLY=<route names>, VIEWPORTS=1440x900,768x1024,390x844.
 */
import { chromium } from 'playwright-core';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';
import { mockAll } from './shoot-readme.mjs';

const out = resolve(process.argv[2] || '/tmp/kc-skins');
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const SKINS = (process.env.SKINS || 'default,retro').split(',');
const ONLY = process.env.ONLY ? process.env.ONLY.split(',') : null;
const VIEWPORTS = (process.env.VIEWPORTS || '1440x900,768x1024,390x844').split(',').map((v) => {
  const [width, height] = v.split('x').map(Number);
  return { width, height };
});

const ROUTES = [
  { name: 'chat', path: '/hypervisor/c_ops', wait: '.route-hypervisor' },
  { name: 'builds', path: '/tasks', wait: '.route-tasks, main' },
  { name: 'build-detail', path: '/tasks/t_checkout', wait: '.tl-row-preview, main' },
  { name: 'apps', path: '/apps', wait: 'main' },
  { name: 'memory', path: '/memory', wait: 'main' },
  { name: 'board', path: '/board', wait: 'main' },
  { name: 'settings', path: '/settings', wait: '.seg, main' },
  { name: 'security', path: '/security', wait: 'main' },
];

const MEMORIES = [
  ['user.preferences.editor', 'vim keybindings everywhere', ['preference']],
  ['project.storefront.deploy_cmd', 'make deploy ENV=staging, then promote with make promote', ['deploy']],
  ['project.api.failures', 'Symptom: 401 on push\nCause: stale App token\nFix: re-mint the token', ['failure']],
  ['project.storefront.north_star', 'Checkout conversion above 4% by launch', []],
].map(([k, value, tags], i) => {
  const [namespace, ...rest] = k.split('.');
  return {
    id: i + 1, namespace: k.split('.').slice(0, -1).join('.'), key: rest.at(-1), value, tags,
    importance: 0.5 + i * 0.1, created_at: 1_763_700_000, updated_at: 1_763_730_000 + i, access_count: 3 + i,
    _ns: namespace,
  };
});

async function mockExtras(page) {
  const json = (r, body) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
  await page.route(/\/api\/mode/, (r) => json(r, {
    readOnly: false, authed: true, authMode: 'oauth2', ctoEnabled: true, boardEnabled: true, scansEnabled: true,
  }));
  await page.route(/\/api\/memory(\/search)?(\?|$)/, (r) => json(r, { memories: MEMORIES, total: MEMORIES.length }));
}

async function measure(page, vp) {
  return page.evaluate((phone) => {
    const overflow = document.documentElement.scrollWidth - window.innerWidth;
    const small = [];
    if (phone) {
      for (const el of document.querySelectorAll('.bottomnav .bn-item, .topbar button, .topbar a')) {
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (r.height < 44) small.push(`${el.className || el.tagName} ${Math.round(r.width)}x${Math.round(r.height)}`);
      }
    }
    return { overflow: overflow > 0 ? overflow : 0, small };
  }, vp.width <= 480);
}

const report = [];
const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const skin of SKINS) {
    for (const vp of VIEWPORTS) {
      for (const r of ROUTES) {
        if (ONLY && !ONLY.includes(r.name)) continue;
        const phone = vp.width <= 480;
        const ctx = await browser.newContext({
          viewport: vp, deviceScaleFactor: 1, colorScheme: 'dark', reducedMotion: 'reduce',
          // A phone is a touch device, so `pointer: coarse` sizing applies.
          isMobile: phone, hasTouch: phone,
        });
        const page = await ctx.newPage();
        await mockAll(page);
        await mockExtras(page);
        // Deterministic layouts (the memory graph seeds from Math.random), so a
        // default-skin shot can be pixel-compared against a baseline run.
        await page.addInitScript(() => {
          let seed = 1119;
          Math.random = () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646;
        });
        await page.addInitScript((s) => {
          localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: 'dark', density: 'comfortable', skin: s }));
        }, skin);
        await page.goto(`${BASE}${r.path}`, { waitUntil: 'load' });
        await page.waitForSelector(r.wait, { timeout: 15000 }).catch(() => console.warn(`  (no ${r.wait} on ${r.name})`));
        await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(2500);
        const file = `${skin}-${r.name}-${vp.width}x${vp.height}.png`;
        await page.screenshot({ path: `${out}/${file}` });
        const m = await measure(page, vp);
        report.push({ file, skin, route: r.name, ...vp, ...m });
        console.log(file, m.overflow ? `OVERFLOW ${m.overflow}px` : '', m.small.length ? `SMALL ${m.small.join(', ')}` : '');
        await ctx.close();
      }
    }
  }
} finally {
  await browser.close();
}
writeFileSync(`${out}/report.json`, JSON.stringify(report, null, 2));
// Overflow fails in either skin. Small targets fail only in Retro: the
// default skin's phone topbar (36px icon buttons, 30px search) predates #1119
// and must stay pixel-identical, so it is reported but not gated here.
const bad = report.filter((x) => x.overflow || (x.skin === 'retro' && x.small.length));
process.exit(bad.length ? 1 : 0);
