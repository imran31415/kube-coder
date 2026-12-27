#!/usr/bin/env node
/**
 * Linked work (#1157): the chat's Builds, Factory runs and watchers, on
 * desktop (1280x800) and narrow (390x844), for a chat with 0, 1 and many
 * linked items. Runs against a dev server whose stores are seeded (the real
 * /linked endpoint answers); pass the three thread ids in THREADS as JSON
 * `{"empty": id, "one": id, "many": id}`.
 *
 * Usage: SHOT_BASE=http://127.0.0.1:3101 THREADS='{...}' node scripts/shoot-linked-work.mjs [out]
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
const TAG = process.env.SKIN ? `-${process.env.SKIN}` : '';
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const THREADS = JSON.parse(process.env.THREADS || '{}');
const VIEWPORTS = { desktop: { width: 1280, height: 800 }, narrow: { width: 390, height: 844 } };

const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const [vp, viewport] of Object.entries(VIEWPORTS)) {
    const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: 'dark' });
    await ctx.addInitScript((skin) => {
      localStorage.setItem('kc.onboardingDone', 'true');
      // SKIN=default shows the Slate skin; unset keeps the product default (Retro).
      if (skin) localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: 'dark', skin }));
    }, process.env.SKIN || '');
    const page = await ctx.newPage();
    for (const [name, id] of Object.entries(THREADS)) {
      await page.goto(`${BASE}/hypervisor/${encodeURIComponent(id)}`, { waitUntil: 'domcontentloaded' });
      await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
      await page.waitForTimeout(2500);
      const head = page.locator('.hv-lw-head');
      const shown = await head.count();
      console.log(`${vp} ${name}: linked section ${shown ? 'shown' : 'absent'}`);
      if (shown) await head.click();
      await page.waitForTimeout(500);
      await page.screenshot({ path: `${out}/linked-${name}-${vp}${TAG}.png` });
      if (name === 'many') {
        await page.getByRole('button', { name: /Show \d+ earlier/ }).click();
        await page.getByRole('button', { name: /CI on #1187/ }).click();
        await page.waitForTimeout(300);
        await page.screenshot({ path: `${out}/linked-many-expanded-${vp}${TAG}.png` });
      }
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
