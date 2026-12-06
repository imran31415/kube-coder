#!/usr/bin/env node
/**
 * Screenshot the Apps page (#988): web apps, other services, and the
 * collapsed agent internals — desktop + mobile, dark + light, plus one shot
 * per viewport with the internals expanded.
 *
 * Usage:  SHOT_BASE=http://127.0.0.1:7070 node scripts/shoot-apps.mjs [output-dir]
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';

const viewports = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile', width: 390, height: 844 },
];
const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const vp of viewports) {
    for (const theme of ['dark', 'light']) {
      const ctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        deviceScaleFactor: 2,
        colorScheme: theme,
      });
      await ctx.addInitScript(() => localStorage.setItem('kc.onboardingDone', 'true'));
      const page = await ctx.newPage();
      await page.goto(`${BASE}/next/apps`, { waitUntil: 'domcontentloaded', timeout: 15000 });
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
      await page.waitForSelector('.apps-section', { timeout: 8000 });
      await page.waitForTimeout(400);
      await page.screenshot({ path: `${out}/apps-${vp.name}-${theme}.png`, fullPage: true });
      console.log(`✓ apps-${vp.name}-${theme}.png`);
      if (theme === 'dark') {
        await page.click('.apps-internals-summary');
        await page.waitForTimeout(200);
        await page.screenshot({ path: `${out}/apps-${vp.name}-${theme}-internals.png`, fullPage: true });
        console.log(`✓ apps-${vp.name}-${theme}-internals.png`);
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
