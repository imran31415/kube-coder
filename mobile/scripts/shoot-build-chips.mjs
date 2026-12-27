/**
 * Build chips in the phone's chat transcript (#1159): the demo chat that
 * started one Build and the one that started three with mixed statuses.
 * Demo mode, so it needs no workspace.
 *
 * Prereq:  node scripts/export-web.mjs --production   (writes dist-production/)
 * Run:     node scripts/shoot-build-chips.mjs [out-dir]
 */
import path from 'node:path';
import { mkdir } from 'node:fs/promises';
import { clickVisible, freshPage, launchBrowser, serveDist, sleep } from './lib/harness.mjs';

const out = path.resolve(process.argv[2] || 'build-chip-shots');
await mkdir(out, { recursive: true });
const { port, close } = await serveDist(import.meta.url, 'dist-production');
const browser = await launchBrowser();
try {
  const page = await freshPage(browser, port);
  await clickVisible(page.getByLabel('Try the demo — no account needed'), 'Try the demo');
  await sleep(1500);
  for (const [name, title] of [['one', 'Triage KC-214'], ['many', 'Ship the chart change']]) {
    await clickVisible(page.getByLabel(/past chats|chats/i), 'Past chats');
    await sleep(600);
    await clickVisible(page.getByText(title, { exact: true }), title);
    await sleep(1500);
    const chips = page.getByLabel(/^Started Build: /);
    const labels = await chips.evaluateAll((els) => els.map((el) => el.getAttribute('aria-label')));
    console.log(`${name}: ${labels.join(' | ')}`);
    await chips.first().scrollIntoViewIfNeeded();
    await page.mouse.wheel(0, -120);
    await sleep(500);
    await page.screenshot({ path: path.join(out, `phone-app-${name}.png`) });
  }
} finally {
  await browser.close();
  close();
}
