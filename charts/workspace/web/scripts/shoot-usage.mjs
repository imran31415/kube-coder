#!/usr/bin/env node
/**
 * Usage page (#1164) on desktop (1280x800) and narrow (390x844), dark.
 * Runs against a dev server; for the demo mix (Claude 30% of 5h and 62%
 * weekly, Codex as of its last run, OpenRouter credits, Gemini unsupported)
 * serve `usage_limits.demo_payload()` from the usage route.
 *
 * Usage: SHOT_BASE=http://127.0.0.1:3100 node scripts/shoot-usage.mjs [out]
 * SKIN=default shows the Slate skin; unset keeps the product default.
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
const TAG = process.env.SKIN ? `-${process.env.SKIN}` : '';
mkdirSync(out, { recursive: true });
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const VIEWPORTS = { desktop: { width: 1280, height: 800 }, narrow: { width: 390, height: 844 } };

const browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
try {
  for (const [vp, viewport] of Object.entries(VIEWPORTS)) {
    const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: 'dark' });
    await ctx.addInitScript((skin) => {
      localStorage.setItem('kc.onboardingDone', 'true');
      if (skin) localStorage.setItem('kube-coder.ui', JSON.stringify({ theme: 'dark', skin }));
    }, process.env.SKIN || '');
    const page = await ctx.newPage();
    await page.goto(`${BASE}/usage`, { waitUntil: 'domcontentloaded' });
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
    await page.getByRole('heading', { level: 2 }).first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(600);
    await page.screenshot({ path: `${out}/usage-${vp}${TAG}.png` });
    await ctx.close();
  }
} finally {
  await browser.close();
}
