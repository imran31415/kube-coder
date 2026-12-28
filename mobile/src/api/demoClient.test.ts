/**
 * Demo mode through the real client (App Review 2.1(a)): every call the
 * reviewer can reach answers from the on-device mock and mutates it the way
 * the real endpoint would, and none of it ever reaches the network.
 *
 * Before runtime demo mode, the Hypervisor thread calls, gateway pairing and
 * several Settings cards had no mock branch (or answered "demo mode"), so the
 * screens showed errors, empty cards or dead buttons.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

vi.mock('react-native', () => ({ Platform: { OS: 'ios' } }));
vi.mock('../store/config', () => ({
  getConfig: () => ({ host: 'https://demo.kube-coder.invalid', token: 'demo-token', mock: true }),
}));

import * as api from './client';
import { DEMO_REPLY_MS, setDemoClock } from '../mock/demoChat';
import { demoUpdate } from '../mock/demoSettings';
import { DEMO_BUILD_WORK_S, DEMO_SCAN_S } from '../mock/mockData';

const fetchSpy = vi.fn(async () => {
  throw new Error('demo mode must not touch the network');
});
beforeAll(() => vi.stubGlobal('fetch', fetchSpy));
afterAll(() => vi.unstubAllGlobals());
afterEach(() => {
  expect(fetchSpy).not.toHaveBeenCalled();
  vi.restoreAllMocks();
});

describe('demo mode — chat', () => {
  it('opens, sends, gets a reply, switches model, renames, stops, deletes, restores', async () => {
    let clock = Date.now();
    setDemoClock(() => clock);
    const threads = await api.listThreads();
    expect(threads.length).toBeGreaterThanOrEqual(3);
    expect((await api.listThreads({ persona: 'cto' })).every((t) => t.persona === 'cto')).toBe(true);

    const t = await api.createThread('hello', 'claude', '/home/dev', 'sonnet');
    expect((await api.getThreadDetail(t.id)).thread.status).toBe('running');
    clock += DEMO_REPLY_MS;
    const d = await api.getThreadDetail(t.id);
    expect(d.thread.status).toBe('idle');
    expect(d.events.at(-1)?.text).toMatch(/simulated/);

    await api.sendThreadMessage(t.id, 'again');
    expect((await api.getThreadDetail(t.id)).thread.status).toBe('running');
    await api.stopThread(t.id);
    expect((await api.getThreadDetail(t.id)).thread.status).toBe('idle');

    expect((await api.setThreadModel(t.id, 'opus')).model).toBe('opus');
    expect((await api.renameThread(t.id, 'Renamed')).title).toBe('Renamed');
    await api.deleteThread(t.id);
    expect((await api.listDeletedThreads()).map((x) => x.id)).toContain(t.id);
    await api.restoreThread(t.id);
    expect((await api.listThreads()).map((x) => x.id)).toContain(t.id);
    await expect(api.getThreadDetail('missing')).rejects.toMatchObject({ status: 404 });
    setDemoClock(() => Date.now());
  });

  it('offers more than one assistant, each with a model picker where it has one', async () => {
    const c = await api.getHypervisorConfig();
    expect(c.assistants.map((a) => a.id)).toEqual(['claude', 'codex', 'ante']);
    expect(c.assistants[1].models?.length).toBeGreaterThan(1);
  });
});

describe('demo mode — Settings cards', () => {
  it('provider keys, MCP servers and the WhatsApp gateway are populated and editable', async () => {
    expect(Object.values(await api.listProviderKeys()).some((k) => k.set)).toBe(true);
    await api.setProviderKey('OPENAI_API_KEY', 'sk-demo-abcd');
    expect((await api.listProviderKeys()).OPENAI_API_KEY.hint).toBe('…abcd');

    expect((await api.listMcpServers()).length).toBeGreaterThan(0);
    expect((await api.saveMcpServer({ name: 'x', command: 'npx', args: [], env: {} })).claude).toBe('ok');

    expect((await api.getGatewayProviders()).map((p) => p.id)).toEqual(['twilio', 'meta']);
    expect((await api.getGatewayCredentials()).configured).toBe(true);
    const test = await api.testGatewayConnection();
    expect(test.ok).toBe(true);
    expect(test.detail).toMatch(/^Simulated in demo mode/);
    expect((await api.createGatewayLink()).code).toMatch(/^\d{6}$/);
    const links = await api.listGatewayLinks();
    await api.deleteGatewayLink(links[0].id);
    expect(await api.listGatewayLinks()).toHaveLength(links.length - 1);
  });

  it('Git identity and SSH key change; the identity is a demo one', async () => {
    await api.setGitConfig('Ada', 'ada@example.com');
    expect((await api.getGithubStatus()).git_config?.user_name).toBe('Ada');
    const before = (await api.getGithubStatus()).ssh?.key_fingerprint;
    expect((await api.generateSshKey('ada@example.com'))?.key_fingerprint).not.toBe(before);
  });

  it('"Restart & update" reads as a pod going down and coming back on the new version', async () => {
    expect((await api.getWorkspaceVersion()).updateAvailable).toBe(true);
    expect((await api.updateWorkspace()).rolled).toBe(true);
    expect((await api.getHealth()).ok).toBe(false);
    demoUpdate.rollingUntil = 0;
    expect((await api.getHealth()).ok).toBe(true);
    expect((await api.getWorkspaceVersion()).updateAvailable).toBe(false);
  });
});

describe('demo mode — usage (#1164)', () => {
  it('answers a Claude, a Codex and an OpenRouter card, Gemini unsupported and one not connected', async () => {
    const usage = await api.getUsageLimits(true);
    const by = Object.fromEntries(usage.providers.map((p) => [p.provider, p]));
    expect(by.claude.windows.map((w) => [w.name, w.used_percent])).toEqual([
      ['5-hour', 30],
      ['Weekly', 62],
      ['Weekly', 12],
    ]);
    expect(by.codex).toMatchObject({ state: 'ok', source: 'last_run' });
    expect(by.codex.as_of).toBeTruthy();
    expect(by.openrouter.balances[0]).toMatchObject({ label: 'Credits left', amount: 7.42 });
    expect(by.gemini.state).toBe('unsupported');
    expect(usage.providers.filter((p) => p.state === 'not_connected')).toHaveLength(1);
  });
});

describe('demo mode — pull requests', () => {
  it('shows a published Build as a ready pull request with its checks', async () => {
    await api.buildPublishAction('publish-demo', 'prepare');
    const published = await api.buildPublishAction('publish-demo', '');
    const pull = await api.getPull('demo/example', published.pr!.number);
    expect(pull).toMatchObject({ repo: 'demo/example', number: 42, label_text: 'Ready', summary: '3 passed', error: null });
    expect(pull.checks.items).toHaveLength(3);
  });

  it('lists pull requests the way the server groups them, and each row opens to the same story', async () => {
    const list = await api.getPulls('ours');
    expect(list).toMatchObject({ scope: 'ours', total: 3, more: 0, stale: false, error: null });
    expect(list.groups.map((g) => g.title)).toEqual(['Needs you', 'Running', 'Ready']);
    for (const listed of list.groups.flatMap((g) => g.pulls)) {
      const one = await api.getPull(listed.repo, listed.number);
      expect(one).toMatchObject({ title: listed.title, label_text: listed.label_text, summary: listed.summary });
    }
    expect(list.groups[0].pulls[0]).toMatchObject({ label: 'checks_failing', summary: '2 passed, 1 failed' });
  });
});

describe('demo mode — actions change state', () => {
  it('a new Build progresses: running → waiting on you → (reply) → done', async () => {
    const t0 = Date.now();
    const now = vi.spyOn(Date, 'now');
    const t = await api.createTask({ prompt: 'Add a dark mode toggle' });
    now.mockReturnValue(t0 + (DEMO_BUILD_WORK_S + 1) * 1000);
    expect((await api.getTask(t.id)).status).toBe('waiting');
    expect((await api.listTasks()).find((x) => x.id === t.id)?.status).toBe('waiting');
    await api.sendMessage(t.id, 'yes, go ahead');
    now.mockReturnValue(t0 + (DEMO_BUILD_WORK_S * 2 + 2) * 1000);
    const done = await api.getTask(t.id);
    expect(done.status).toBe('done');
    expect(done.output).toMatch(/> yes, go ahead/);
  });

  it('a Build a restart stopped continues into a new one, once (#957)', async () => {
    const old = (await api.listTasks()).find((t) => t.status === 'terminated')!;
    expect((await api.getTask(old.id)).can_continue).toBe(true);
    const next = await api.continueTask(old.id);
    expect(next.status).toBe('running');
    expect(next.continued_from).toBe(old.id);
    const after = await api.getTask(old.id);
    expect(after.can_continue).toBe(false);
    expect(after.continued_by).toBe(next.id);
    await expect(api.continueTask(old.id)).rejects.toMatchObject({ status: 409, code: 'already_continued' });
  });

  it('Mission Control: answering a waiting card and Kill move the cards', async () => {
    const card = (q: Awaited<ReturnType<typeof api.getMissionQueue>>, id: string) =>
      q.cards.find((c) => c.id === id)!;
    let q = await api.getMissionQueue();
    expect(card(q, 'build:d4e5f6').state).toBe('waiting');
    await api.sendMessage('d4e5f6', '1');
    q = await api.getMissionQueue();
    expect(card(q, 'build:d4e5f6').state).toBe('running');
    await api.killTask('a1b2c3');
    q = await api.getMissionQueue();
    expect(card(q, 'build:a1b2c3').state).toBe('done');
    // Every card opens something that exists.
    for (const c of q.cards) {
      if (c.kind === 'chat') await expect(api.getThreadDetail(c.ref_id)).resolves.toBeTruthy();
      else await expect(api.getTask(c.ref_id)).resolves.toBeTruthy();
    }
  });

  it('Feed dismiss removes the row and the unread count follows', async () => {
    const items = await api.listFeed();
    const unread = await api.feedUnreadCount();
    const target = items.find((i) => !i.read)!;
    await api.dismissFeedItem(target.id);
    expect((await api.listFeed()).map((i) => i.id)).not.toContain(target.id);
    expect(await api.feedUnreadCount()).toBe(unread - 1);
  });

  it('Files rename and delete change the listing; image previews have pixels', async () => {
    expect(await api.renameFile('notes.md', 'notes-old.md')).toBe('notes-old.md');
    expect((await api.listFiles('')).entries.map((e) => e.name)).toContain('notes-old.md');
    await api.deleteFile('notes-old.md');
    expect((await api.listFiles('')).entries.map((e) => e.name)).not.toContain('notes-old.md');
    await expect(api.deleteFile('nope.txt')).rejects.toBeInstanceOf(api.ApiError);
    expect((await api.listFiles('kube-coder')).entries.length).toBeGreaterThan(0);
    expect(api.fileRawUrl('screenshots/dashboard.png')).toMatch(/^data:image\/png;base64,/);
  });

  it('a new scan runs then reports; findings can be dismissed and stay dismissed', async () => {
    const id = await api.createScan({ port: 3000, mode: 'quick' });
    expect((await api.getScan(id)).status).toBe('running');
    vi.spyOn(Date, 'now').mockReturnValue(Date.now() + (DEMO_SCAN_S + 1) * 1000);
    const done = await api.getScan(id);
    expect(done.status).toBe('done');
    expect(done.findings.length).toBeGreaterThan(0);
    await api.setFindingDisposition(id, String(done.findings[0].id), 'dismissed');
    expect((await api.getScan(id)).dispositions).toEqual({ [String(done.findings[0].id)]: 'dismissed' });
  });

  it('stopping a running scan stops it', async () => {
    const id = await api.createScan({ port: 3000, mode: 'standard' });
    await api.stopScan(id);
    expect((await api.getScan(id)).status).toBe('stopped');
  });
});
