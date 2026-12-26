#!/usr/bin/env node
/**
 * The README's "Appearance & design" comparison grid: the same screens, in the
 * same state with the same mock workspace, in every look the dashboard has —
 * Retro (one palette), Slate dark and Slate light — so only the look differs.
 *
 *   yarn --cwd charts/workspace/web build
 *   python3 charts/workspace/web/dev_server.py 7070 &
 *   node charts/workspace/web/scripts/shoot-appearance.mjs docs/screenshots/readme/appearance
 *
 * Writes `<screen>-<look>.png`: five desktop screens at 1440×900 and one phone
 * screen at 390×844, each in `retro`, `slate-dark` and `slate-light`. Data comes
 * from shoot-readme.mjs's `mockAll`, so no real workspace data appears.
 *
 * The PNGs are shot at deviceScaleFactor 1 and, when python3 with Pillow is on
 * PATH, re-encoded to a 256-colour palette to keep the README light. Set
 * KC_PNG_QUANTIZE=0 to keep the raw captures.
 *
 * The Home dock shows emoji icons: install an emoji font (e.g. Noto Color
 * Emoji under ~/.local/share/fonts) or they render as empty boxes.
 *
 * Env: SHOT_BASE (default http://127.0.0.1:7070), ONLY=<screen names>.
 */
import { chromium } from 'playwright-core';
import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';
import { mockAll } from './shoot-readme.mjs';

const out = resolve(process.argv[2] || 'docs/screenshots/readme/appearance');
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const ONLY = process.env.ONLY ? process.env.ONLY.split(',') : null;

// Retro has a single palette (ui.ts: the light/dark toggles hide while it is
// on), so it is one column; Slate is saved as skin 'default'.
const LOOKS = [
  { name: 'retro', skin: 'retro', theme: 'dark' },
  { name: 'slate-dark', skin: 'default', theme: 'dark' },
  { name: 'slate-light', skin: 'default', theme: 'light' },
];

const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };
const SCREENS = [
  { name: 'home', path: '/desktop', wait: 'main', viewport: DESKTOP },
  { name: 'builds', path: '/tasks/t_checkout', wait: '.tl-row-preview', viewport: DESKTOP },
  { name: 'chat', path: '/hypervisor/c_ops', wait: '.route-hypervisor', viewport: DESKTOP },
  { name: 'mission', path: '/mission', wait: '.route-mission', viewport: DESKTOP },
  { name: 'settings', path: '/settings', wait: '[aria-label="Skin"]', viewport: DESKTOP, scrollTo: '[aria-label="Skin"]' },
  { name: 'phone-mission', path: '/mission', wait: '.route-mission', viewport: PHONE, phone: true },
];

function quantize(files) {
  if (process.env.KC_PNG_QUANTIZE === '0' || files.length === 0) return;
  const py = [
    'import sys',
    'from PIL import Image',
    'for f in sys.argv[1:]:',
    '    im = Image.open(f).convert("RGB")',
    '    im.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(f, optimize=True)',
  ].join('\n');
  try {
    execFileSync('python3', ['-c', py, ...files], { stdio: 'inherit' });
  } catch {
    console.warn('python3 + Pillow not available: PNGs left unquantized');
  }
}

mkdirSync(out, { recursive: true });
const written = [];
const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const s of SCREENS) {
    if (ONLY && !ONLY.includes(s.name)) continue;
    for (const look of LOOKS) {
      const ctx = await browser.newContext({
        viewport: s.viewport, deviceScaleFactor: 1, colorScheme: look.theme, reducedMotion: 'reduce',
        isMobile: !!s.phone, hasTouch: !!s.phone,
      });
      const page = await ctx.newPage();
      await mockAll(page);
      await page.addInitScript((prefs) => localStorage.setItem('kube-coder.ui', JSON.stringify(prefs)),
        { skin: look.skin, theme: look.theme, density: 'comfortable' });
      await page.goto(`${BASE}${s.path}`, { waitUntil: 'load' });
      await page.waitForSelector(s.wait, { timeout: 15000 }).catch(() => console.warn(`  (no ${s.wait} on ${s.name})`));
      await page.evaluate(() => document.fonts.ready);
      if (s.scrollTo) {
        await page.locator(s.scrollTo).first().evaluate((el) => el.scrollIntoView({ block: 'center' })).catch(() => {});
      }
      await page.waitForTimeout(1500);
      const file = `${out}/${s.name}-${look.name}.png`;
      await page.screenshot({ path: file });
      written.push(file);
      await ctx.close();
      console.log(`${s.name}-${look.name}.png`);
    }
  }
} finally {
  await browser.close();
}
quantize(written);
