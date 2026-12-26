/**
 * The README's mobile image: four phone frames from the mock web build, in the
 * default Retro skin, ending on the control that switches it.
 *
 *   npm run export:web && node scripts/shoot-readme.mjs [out.png]
 */
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import handler from 'serve-handler';

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const out = path.resolve(process.argv[2] || path.join(root, '../docs/screenshots/readme/mobile-app.png'));
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

const server = http.createServer((req, res) =>
  handler(req, res, { public: path.join(root, 'dist'), rewrites: [{ source: '**', destination: '/index.html' }] }));
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const url = `http://127.0.0.1:${server.address().port}/`;

/** Screens stay mounted under each other, so click the match that is on top. */
async function click(locator) {
  for (let tries = 0; tries < 40; tries++) {
    for (const el of await locator.all()) {
      const onTop = await el.evaluate((node) => {
        const r = node.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return !!r.width && !!hit && (node.contains(hit) || hit.contains(node));
      }).catch(() => false);
      if (onTop) return el.click();
    }
    await pause(120);
  }
  throw new Error(`never became clickable: ${locator}`);
}
async function go(page, label) {
  await click(page.getByLabel('Open menu'));
  await pause(450);
  await click(page.getByLabel('Show Workspace'));
  await pause(250);
  await click(page.getByLabel(`Go to ${label}`));
  await pause(700);
}

const SHOTS = [
  ['Home', (page) => go(page, 'Desktop')],
  ['Chat', async (page) => {
    await click(page.getByLabel(/^Past chats/));
    await pause(400);
    await click(page.getByText('Ship the chart change'));
  }],
  ['Build session', async (page) => {
    await go(page, 'Builds');
    await click(page.getByText('Add a /healthz endpoint to server.py and a unit test for it'));
  }],
  ['Settings: pick a skin', (page) => go(page, 'Settings')],
];

const browser = await chromium.launch();
try {
  const frames = await Promise.all(SHOTS.map(async ([title, open]) => {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    const page = await ctx.newPage();
    page.setDefaultTimeout(10000);
    await page.goto(url);
    await page.getByLabel('Open menu').first().waitFor();
    await open(page);
    await pause(900);
    const png = (await page.screenshot()).toString('base64');
    return `<figure><img src="data:image/png;base64,${png}"><figcaption>${title}</figcaption></figure>`;
  }));
  const sheet = await browser.newPage({ viewport: { width: 1480, height: 820 }, deviceScaleFactor: 2 });
  await sheet.setContent(`<style>
    body { margin: 0; height: 820px; display: flex; justify-content: center; align-items: center; gap: 34px; background: #34446a; }
    figure { margin: 0; text-align: center; }
    img { display: block; width: 300px; border: 10px solid #1b1d22; border-radius: 26px; }
    figcaption { margin-top: 18px; color: #fff; font: 600 17px system-ui, sans-serif; }
  </style>${frames.join('')}`);
  await sheet.screenshot({ path: out });
  console.log(out);
} finally {
  await browser.close();
  server.close();
}
