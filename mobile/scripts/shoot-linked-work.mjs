/**
 * Linked work on the phone (#1157): the chat header with 0, 1 and many linked
 * items, and the sheet the badge opens. Demo mode, so it needs no workspace.
 *
 * Prereq:  node scripts/export-web.mjs --production   (writes dist-production/)
 * Run:     node scripts/shoot-linked-work.mjs [out-dir]
 */
import path from 'node:path';
import { mkdir } from 'node:fs/promises';
import { clickVisible, freshPage, launchBrowser, serveDist, sleep, visibleNth } from './lib/harness.mjs';

const out = path.resolve(process.argv[2] || 'linked-work-shots');
await mkdir(out, { recursive: true });
const { port, close } = await serveDist(import.meta.url, 'dist-production');
const browser = await launchBrowser();
try {
  const page = await freshPage(browser, port);
  await clickVisible(page.getByLabel('Try the demo — no account needed'), 'Try the demo');
  await sleep(1500);
  for (const [name, title] of [['none', 'What should I focus on?'], ['one', 'Triage KC-214'], ['many', 'Ship the chart change']]) {
    await clickVisible(page.getByLabel(/past chats|chats/i), 'Past chats');
    await sleep(600);
    await clickVisible(page.getByText(title, { exact: true }), title);
    await sleep(1500);
    const shown = (await visibleNth(page.getByLabel(/^Linked work:/))) >= 0;
    console.log(`${name}: Linked work button ${shown ? 'shown' : 'absent'}`);
    await page.screenshot({ path: path.join(out, `phone-${name}-header.png`) });
    if (shown) {
      await clickVisible(page.getByLabel(/^Linked work:/), 'Linked work');
      await sleep(800);
      await page.screenshot({ path: path.join(out, `phone-${name}-sheet.png`) });
      await clickVisible(page.getByLabel('Close', { exact: true }), 'Close');
      await sleep(500);
    }
  }
} finally {
  await browser.close();
  close();
}
