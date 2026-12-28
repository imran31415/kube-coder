/**
 * Runtime demo mode gate (App Review 2.1(a)).
 *
 * Apple rejected the iOS build because a reviewer with no account could not
 * reach the app's features. The fix is an in-app demo mode reachable from
 * onboarding in the PRODUCTION build. This gate drives exactly that build:
 *
 *   1. a production web export (no EXPO_PUBLIC_MOCK) boots to onboarding,
 *      with "Try the demo" offered and the old read-only live demo gone;
 *   2. tapping it lands in the app, and a reload stays in demo mode;
 *   3. every drawer destination renders, with no error banner, no refusal and
 *      no request leaving the page (demo mode is fully on-device);
 *   4. the core actions answer: a chat send gets a (simulated) reply, a new
 *      Build starts and opens, a Feed link opens its chat, and the chat's
 *      Linked work sheet opens the Build it lists (#1157), and a Build chip
 *      in the transcript shows its status and opens that Build (#1159);
 *   5. Settings' connect/sign-in flows (WhatsApp test + pairing, SSH key, MCP
 *      toggle) answer with a labelled simulated result, never an error;
 *   6. Settings → "Exit demo mode" returns to onboarding, and a reload stays
 *      there.
 *
 * Prereq:  node scripts/export-web.mjs --production   (writes dist-production/)
 * Run:     node scripts/check-demo.mjs                (or: npm run check:demo)
 * Output:  PASS/FAIL lines; exit 1 on any failure. Screenshots of every
 *          screen land in $SHOTS_DIR if set.
 */
import path from 'node:path';
import { mkdir } from 'node:fs/promises';
import {
  clickVisible,
  freshPage,
  launchBrowser,
  makeReport,
  openDrawerAndGo,
  serveDist,
  sleep,
  visibleNth,
  waitVisible,
} from './lib/harness.mjs';

const shotsDir = process.env.SHOTS_DIR || null;
if (shotsDir) await mkdir(shotsDir, { recursive: true });

const DEMO_BUTTON = 'Try the demo — no account needed';

// Every drawer destination (src/navGroups.ts), in drawer order. Controller
// is present because demo mode includes a mock controller connection.
const SCREENS = [
  'Overview', 'Feed', 'Factory', 'Builds', 'Pull requests', 'Security', 'Walkie-Talkie', 'Triggers',
  'Desktop', 'Apps', 'T3 Code', 'Files', 'Metrics', 'Usage',
  'Memory', 'Skills', 'Docs',
  'Controller', 'Settings',
];

// What a screen shows when a call failed or was refused. Any of these on
// screen in demo mode is a dead end for a reviewer.
const BAD_TEXT = [
  /Network error/i,
  /Not configured/i,
  /Request timed out/i,
  /Couldn't (load|reach)/i,
  /Could not connect/i,
  /^demo mode$/m, // the old bare 'demo mode' refusal
  /Failed to (load|send|rename|stop|switch)/i,
  /not available on this workspace/i,
];

const { port, close } = await serveDist(import.meta.url, 'dist-production');
const browser = await launchBrowser();
const report = makeReport();
const origin = `http://127.0.0.1:${port}`;

const page = await freshPage(browser, port);
// window.confirm/alert drive the demo's dialogs on web: accept them.
page.on('dialog', (d) => void d.accept());
const external = new Set();
page.on('request', (r) => {
  const url = r.url();
  if (url.startsWith(origin) || /^(data|blob|about):/.test(url)) return;
  external.add(url);
});
const pageErrors = [];
page.on('pageerror', (e) => pageErrors.push(e.message));

async function shot(name) {
  if (shotsDir) await page.screenshot({ path: path.join(shotsDir, `${name}.png`) });
}

/** The topmost screen's visible text (hidden tab screens stay in the DOM). */
async function visibleText() {
  return page.evaluate(() => {
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      const t = n.textContent?.trim();
      if (!el || !t) continue;
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || r.bottom < 0 || r.top > innerHeight) continue;
      const x = Math.min(Math.max(r.x + r.width / 2, 0), innerWidth - 1);
      const y = Math.min(Math.max(r.y + r.height / 2, 0), innerHeight - 1);
      const top = document.elementFromPoint(x, y);
      if (top && (top === el || el.contains(top) || top.contains(el))) out.push(t);
    }
    return out.join('\n');
  });
}

async function noErrors(label) {
  const text = await visibleText();
  const bad = BAD_TEXT.find((re) => re.test(text));
  report.check(!bad, `${label}: no error or refusal on screen`, bad ? String(bad) : '');
}

// ---- 1. onboarding ---------------------------------------------------------
{
  const demo = await visibleNth(page.getByLabel(DEMO_BUTTON));
  report.check(demo >= 0, 'production build boots to onboarding with "Try the demo"');
  const live = await page.getByText('Explore the public demo').count();
  report.check(live === 0, 'the read-only live demo button is gone');
  await shot('00-onboarding');
}

// ---- 2. enter, and survive a reload ----------------------------------------
await clickVisible(page.getByLabel(DEMO_BUTTON), 'Try the demo');
await waitVisible(page.getByLabel('Open menu'), 'app shell after entering demo');
report.check(true, 'entering demo mode lands in the app');
await sleep(1200);
await shot('01-chat-home');

await page.reload();
await sleep(1600);
const stayed = (await visibleNth(page.getByLabel('Open menu'))) >= 0;
const backToOnboarding = (await visibleNth(page.getByLabel(DEMO_BUTTON))) >= 0;
report.check(stayed && !backToOnboarding, 'demo mode survives a reload');

// ---- 3. chat: open a thread, send, get the simulated reply -----------------
{
  const past = page.getByLabel(/past chats|chats/i);
  if ((await visibleNth(past)) >= 0) {
    await clickVisible(past, 'Past chats');
    await sleep(600);
    await shot('02-chat-list');
    await clickVisible(page.getByText('Ship the chart change'), 'seeded thread');
    await sleep(1500);
    const text = await visibleText();
    report.check(/helm lint/i.test(text) || /storefront/i.test(text), 'a seeded chat opens with its transcript');
    await shot('03-chat-thread');
  } else {
    report.fail('Past chats button is visible');
  }
  const composer = page.getByPlaceholder('Message Kube-Coder…');
  const box = await waitVisible(composer, 'chat composer');
  await box.fill('Run the tests please');
  await clickVisible(page.getByLabel('Send message'), 'Send message');
  await sleep(600);
  // The simulated agent is "working": the stop button replaces send.
  report.check((await visibleNth(page.getByLabel('Stop the agent'))) >= 0, 'a chat send shows the agent working');
  await sleep(4500);
  const after = await visibleText();
  report.check(/simulated on your device/i.test(after), 'a chat send gets a simulated reply');
  await noErrors('Chat');
  await shot('04-chat-reply');
}

// ---- 3b. Linked work (#1157): the chat's Builds, run and watcher ------------
try {
  await clickVisible(page.getByLabel(/^Linked work:/), 'Linked work button');
  await sleep(800);
  const text = await visibleText();
  const missing = [/Linked work/, /needs you/, /Refund not received/, /#1187/].filter((re) => !re.test(text));
  report.check(missing.length === 0, "Linked work: the header badge opens the chat's Builds, Factory run and PR",
    missing.map(String).join(' '));
  report.check(/Show 1 earlier/.test(text), 'Linked work: work that ended over 24h ago is folded');
  await shot('05-linked-work');
  await clickVisible(page.getByLabel(/^Build: Add a \/healthz endpoint/), 'a linked Build row');
  await sleep(1500);
  report.check(/healthz/.test(await visibleText()), 'Linked work: a Build row opens that Build');
  await noErrors('Linked work');
  await shot('06-linked-build');
  if ((await visibleNth(page.getByLabel('Open menu'))) < 0) {
    await clickVisible(page.getByLabel(/back/i), 'back button');
    await sleep(600);
  }
} catch (e) {
  report.fail('Linked work: opens from the chat header', e.message);
}

// ---- 3c. Build chips (#1159): a create_task call in the transcript ----------
try {
  // 3b left the Builds tab on screen: back to the chat it came from.
  await openDrawerAndGo(page, 'Chat');
  await sleep(600);
  if ((await page.getByLabel(/^Started Build: /).count()) === 0) {
    await clickVisible(page.getByLabel(/past chats|chats/i), 'Past chats');
    await sleep(600);
    await clickVisible(page.getByText('Ship the chart change'), 'seeded thread');
    await sleep(1500);
  }
  const chips = page.getByLabel(/^Started Build: /);
  const labels = await chips.evaluateAll((els) => els.map((el) => el.getAttribute('aria-label') || ''));
  const want = [
    /^Started Build: Add a \/healthz endpoint.*, running$/,
    /^Started Build: Refactor the auth middleware.*, needs you$/,
    /^Started Build: Review a completed Build.*, completed$/,
  ];
  const missing = want.filter((re) => !labels.some((l) => re.test(l)));
  report.check(missing.length === 0, "Build chips: the chat's create_task calls show each Build and its status",
    missing.length ? `${missing.map(String).join(' ')}; on screen: ${labels.join(' | ')}` : '');
  const healthz = page.getByLabel(/^Started Build: Add a \/healthz endpoint/).first();
  await healthz.scrollIntoViewIfNeeded();
  await sleep(400);
  await shot('06b-build-chips');
  await healthz.click();
  await sleep(1500);
  report.check(/healthz/.test(await visibleText()), 'Build chips: a tap opens that Build');
  await noErrors('Build chip');
  if ((await visibleNth(page.getByLabel('Open menu'))) < 0) {
    await clickVisible(page.getByLabel(/back/i), 'back button');
    await sleep(600);
  }
} catch (e) {
  report.fail('Build chips: shown in the seeded chat', e.message);
}

// ---- 4. every drawer destination -------------------------------------------
for (const [i, label] of SCREENS.entries()) {
  try {
    await openDrawerAndGo(page, label);
    await sleep(1300);
    await noErrors(label);
    const text = await visibleText();
    report.check(!/^\s*$/.test(text), `${label}: renders content`);
    await shot(`${String(i + 10).padStart(2, '0')}-${label.toLowerCase().replace(/[^a-z]+/g, '-')}`);
  } catch (e) {
    report.fail(`${label}: reachable from the drawer`, e.message);
  }
}

// ---- 4b. Apps: an agent's port sits in the collapsed internals (#998) ------
try {
  await openDrawerAndGo(page, 'Apps');
  await sleep(900);
  const before = await visibleText();
  report.check(
    /Web apps/i.test(before) && /Other services/i.test(before) && !/:41873/.test(before),
    "Apps: sectioned, with the agent's port hidden until asked for",
  );
  await clickVisible(page.getByLabel(/Agent and tool internals/), 'internals toggle');
  await sleep(500);
  const after = await visibleText();
  report.check(/:41873/.test(after) && /claude/.test(after), 'Apps: expanding internals shows the agent port');
  await shot('18b-apps-internals');
} catch (e) {
  report.fail('Apps: internals section expands', e.message);
}

// ---- 4c. Usage: one card per provider, from the demo mock (#1164) ---------
try {
  await openDrawerAndGo(page, 'Usage');
  await sleep(900);
  const text = await visibleText();
  report.check(
    /Claude subscription/.test(text) && /30% used/.test(text) && /resets in 2h 1\dm/.test(text),
    'Usage: the Claude card shows its 5-hour window and when it resets',
  );
  report.check(/from the last Codex run at/.test(text), 'Usage: the Codex card says it is as of the last run');
  report.check(/Credits left/.test(text) && /\$7\.42/.test(text), 'Usage: OpenRouter shows its credits');
  await shot('18c-usage');
  // Below the cards, so scroll to it before reading the screen.
  await page.getByText(/^Not connected/).last().scrollIntoViewIfNeeded();
  await sleep(400);
  report.check(/Not connected/.test(await visibleText()), 'Usage: providers that are not connected are listed together');
  await noErrors('Usage');
} catch (e) {
  report.fail('Usage: cards render in demo mode', e.message);
}

// ---- 5. a new Build starts and opens ---------------------------------------
try {
  await openDrawerAndGo(page, 'Builds');
  await clickVisible(page.getByLabel('New task'), 'New task');
  const prompt = await waitVisible(page.getByPlaceholder(/Describe the task/), 'task prompt');
  await prompt.fill('Add a dark mode toggle');
  await clickVisible(page.getByLabel('Start task'), 'Start task');
  await sleep(1800);
  const text = await visibleText();
  report.check(/Add a dark mode toggle/.test(text), 'a new Build starts and opens');
  await noErrors('New Build');
  await shot('30-new-build');
} catch (e) {
  report.fail('a new Build starts and opens', e.message);
}

// ---- 6. a Feed link opens its chat (the in-app deep-link path) -------------
try {
  if ((await visibleNth(page.getByLabel('Open menu'))) < 0) {
    await clickVisible(page.getByLabel(/back/i), 'back button');
    await sleep(600);
  }
  await openDrawerAndGo(page, 'Feed');
  await clickVisible(page.getByText('Open thread', { exact: true }), 'Feed: Open thread');
  await sleep(1500);
  report.check(/Three things, in order/.test(await visibleText()), 'a Feed link opens the chat it points at');
} catch (e) {
  report.fail('a Feed link opens the chat it points at', e.message);
}

// ---- 7. Settings: connect/sign-in flows answer with a simulated result -----
/** Click a button by its label wherever it sits on the long Settings page. */
async function tap(label) {
  const loc = page.getByLabel(label, { exact: true });
  const n = await loc.count();
  for (let i = 0; i < n; i++) {
    const el = loc.nth(i);
    await el.scrollIntoViewIfNeeded().catch(() => {});
    if (await el.evaluate((e) => e.getBoundingClientRect().width > 0).catch(() => false)) {
      await el.click();
      return;
    }
  }
  throw new Error(`no visible "${label}"`);
}
const seen = async (re) => (await page.getByText(re).count()) > 0;
try {
  await openDrawerAndGo(page, 'Settings');
  await tap('Test connection');
  await sleep(900);
  report.check(await seen(/Simulated in demo mode/), 'WhatsApp "Test connection" gives a simulated result');
  await tap('Link WhatsApp');
  await sleep(600);
  report.check(await seen('482913'), 'WhatsApp "Link" shows a pairing code');
  await tap('Replace SSH key');
  await sleep(900);
  report.check(await seen(/demo0001/), 'SSH "Replace key" generates a new (demo) key');
  await tap('Enable postgres');
  await sleep(600);
  report.check((await page.getByLabel('Disable postgres').count()) > 0, 'an MCP server can be toggled');
  await noErrors('Settings actions');
  await shot('26-settings-actions');
} catch (e) {
  report.fail('Settings actions', e.message);
}

// ---- 8. nothing left the device --------------------------------------------
report.check(external.size === 0, 'demo mode made no network request off the page',
  [...external].slice(0, 5).join(' '));
report.check(pageErrors.length === 0, 'no uncaught page errors', pageErrors.slice(0, 3).join(' | '));

// ---- 9. exit demo mode -----------------------------------------------------
try {
  await tap('Exit demo mode');
  await waitVisible(page.getByLabel(DEMO_BUTTON), 'onboarding after exit');
  report.check(true, 'Exit demo mode returns to onboarding');
  await page.reload();
  await sleep(1600);
  report.check((await visibleNth(page.getByLabel(DEMO_BUTTON))) >= 0, 'and stays out of demo mode after a reload');
  await shot('40-after-exit');
} catch (e) {
  report.fail('Exit demo mode returns to onboarding', e.message);
}

await browser.close();
close();
process.exit(report.finish());
