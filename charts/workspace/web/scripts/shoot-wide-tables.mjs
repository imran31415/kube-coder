#!/usr/bin/env node
/**
 * Visual QA for wide markdown tables in the Hypervisor chat: cells must not
 * break mid-token ("$263K" → "$26 / 3K"), a wide table may use the pane's
 * side gutters, and the "Full-width chat" setting lifts the ~900px measure.
 * Mocks /api/hypervisor so the transcript is deterministic.
 *
 * Usage: SHOT_BASE=http://127.0.0.1:7070 SHOT_TAG=after \
 *          node scripts/shoot-wide-tables.mjs [output-dir]
 *   SHOT_WIDE=1 also shoots desktop with Full-width chat switched on.
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromiumPath } from './chromium-path.mjs';

const out = resolve(process.argv[2] || '/home/dev/screenshots');
mkdirSync(out, { recursive: true });

const CHROMIUM = chromiumPath();
const BASE = process.env.SHOT_BASE || 'http://127.0.0.1:7070';
const TAG = process.env.SHOT_TAG || 'shot';

const now = 1_752_300_000;
const CONFIG = {
  enabled: true,
  defaultAssistant: 'claude',
  workdir: '/home/dev',
  readOnly: false,
  assistants: [{ id: 'claude', label: 'Claude', default: true, model: 'opus' }],
};
const THREADS = [
  { id: 't1', title: 'Nonprofit event top-level items', assistant: 'claude', status: 'idle', created_at: now - 9000, updated_at: now - 600 },
];

const ROWS = [
  ['1', 'ShelterBox USA (SB HQ)', 'FY25', 'SB donor event', '$788K', '$2K', 'not found', 'Dec', '~200', '—'],
  ['2', 'Grace Fisher Foundation', 'FY25', 'Fundraiser / Winter Showcase', '$338K', '(lumped)', 'Granada', 'Dec', '?', 'Y'],
  ['3', 'CARE4Paws', 'FY25', 'Happy Tails', '$249K', '(lumped)', 'Cabrillo Pavilion', 'May', '~200', '—'],
  ['4', 'Peabody Charter School', 'FY24', 'Jog-a-thon', '$244K', '—', 'school', '—', '—', '—'],
  ['5', 'Hearts Aligned', 'FY25', 'Hearts to Hearts Luncheon', '$230K', '$50K', 'Bacara (yr 1: Cabrillo Pavilion)', 'Feb', '~250', 'Y'],
  ['6', 'SB Police Activities League', 'FY25', 'Putting Kids First', '$230K', '$17K', 'Carriage & Western Art Museum', 'Apr', '250', '—'],
  ['7', 'Girls Inc. of Carpinteria', 'FY25', 'Gala', '$223K', '$25K', 'Own campus', 'Feb', '?', '—'],
  ['8', 'Fund for Santa Barbara', 'FY24', 'Bread & Roses', '$210K', '$14K', 'SBCC Great Meadow', 'Oct', '~450', '—'],
  ['9', 'SB Channelkeeper', 'FY24', 'Blue Water Ball', '$202K', '$24K', 'Cabrillo Pavilion', 'Mar', '200+', '—'],
  ['10', 'Dream Foundation (Dalmatian Dreams)', 'FY24', 'No Gala Gala / Flower Empower Luncheon', '$200K', '$35K', 'Rosewood Miramar (earlier estates)', 'Oct', '~150-250', '—'],
  ['11', "St. Vincent's", 'FY25', 'Golf Classic; Fashion Show lunch', '$190K', '$43K', 'Montecito Club; Rosewood', 'Oct/Nov', '~80 golfers', '—'],
];
const HEAD = ['#', 'Org', 'Filing yr', 'Biggest event', 'Receipts', 'Venue +F&B', 'Main venue (recent)', 'Mo.', 'Guests', 'HubSpot'];
const table = [
  `| ${HEAD.join(' | ')} |`,
  `|${HEAD.map(() => '---').join('|')}|`,
  ...ROWS.map((r) => `| ${r.join(' | ')} |`),
].join('\n');

let seq = 0;
const ev = (o) => ({ seq: (seq += 1), ts: now + seq, ...o });
const say = (role, text) => ev({ role, type: 'message', text });
const EVENTS = [
  say('user', 'List the mid-size benefit events with receipts, venue spend and the venue they used.'),
  say(
    'assistant',
    `**T2: mid-size benefits** (65 orgs; top 11 by receipts, the rest are in the spreadsheet)\n\n${table}\n\nReceipts are from the latest Form 990 filing; "(lumped)" means venue and F&B were reported as one line.`,
  ),
];

async function mockHv(page) {
  await page.route('**/api/hypervisor/config', (r) =>
    r.fulfill({ contentType: 'application/json', body: JSON.stringify(CONFIG) }),
  );
  await page.route('**/api/hypervisor/threads', (r) =>
    r.fulfill({ contentType: 'application/json', body: JSON.stringify({ threads: THREADS }) }),
  );
  await page.route('**/api/hypervisor/threads/**', (r) =>
    r.fulfill({ contentType: 'application/json', body: JSON.stringify({ thread: THREADS[0], events: EVENTS }) }),
  );
}

async function shoot(browser, { name, viewport, theme, wide = false, chatsCollapsed = true }) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: theme });
  await ctx.addInitScript(
    ([t, w, c]) => {
      localStorage.setItem('kc.onboardingDone', 'true');
      localStorage.setItem('kc.theme', t);
      localStorage.setItem('kc.hv.wideChat', w ? '1' : '0');
      localStorage.setItem('kc.hvSidebarCollapsed', c ? '1' : '0');
    },
    [theme, wide, chatsCollapsed],
  );
  const page = await ctx.newPage();
  await mockHv(page);
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded', timeout: 20000 });
  await page.evaluate((t) => {
    document.documentElement.setAttribute('data-theme', t);
    window.history.pushState({}, '', '/hypervisor/t1');
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, theme);
  await page.waitForSelector('.hv-prose table', { timeout: 15000 });
  await page.waitForTimeout(500);
  // Bring the table to the top of the transcript.
  await page.evaluate(() => {
    const t = document.querySelector('.hv-transcript');
    const tbl = document.querySelector('.hv-prose table');
    if (t && tbl) t.scrollTop += tbl.getBoundingClientRect().top - t.getBoundingClientRect().top - 60;
  });
  await page.waitForTimeout(250);
  const m = await page.evaluate(() => {
    const tbl = document.querySelector('.hv-prose table');
    const pane = document.querySelector('.hv-transcript');
    const cells = [...document.querySelectorAll('.hv-prose td')];
    // A cell is "shredded" if a single token got split across lines.
    const shredded = cells.filter((td) => {
      const r = document.createRange();
      r.selectNodeContents(td);
      const lines = new Set([...r.getClientRects()].map((x) => Math.round(x.top)));
      return lines.size > 1 && !/\s/.test(td.textContent.trim());
    }).map((td) => td.textContent.trim());
    return {
      table: Math.round(tbl.getBoundingClientRect().width),
      pane: pane ? Math.round(pane.clientWidth) : 0,
      scrolls: (tbl.closest('.hv-tablewrap') || tbl).scrollWidth > (tbl.closest('.hv-tablewrap') || tbl).clientWidth + 1,
      shredded,
    };
  });
  const file = `${TAG}-${name}.png`;
  await page.screenshot({ path: `${out}/${file}`, fullPage: false });
  console.log(`✓ ${file}  table=${m.table}px pane=${m.pane}px scrolls=${m.scrolls} shredded=${JSON.stringify(m.shredded)}`);
  await ctx.close();
}

const browser = await chromium.launch({ executablePath: CHROMIUM, headless: true });
try {
  await shoot(browser, { name: 'desktop-dark', viewport: { width: 1280, height: 720 }, theme: 'dark' });
  await shoot(browser, { name: 'desktop-dark-chatlist', viewport: { width: 1280, height: 720 }, theme: 'dark', chatsCollapsed: false });
  if (process.env.SHOT_WIDE) {
    await shoot(browser, { name: 'desktop-dark-fullwidth', viewport: { width: 1280, height: 720 }, theme: 'dark', wide: true });
  }
  await shoot(browser, { name: 'mobile-dark', viewport: { width: 390, height: 844 }, theme: 'dark' });
} finally {
  await browser.close();
}
console.log(`\nSaved to ${out}`);
