/**
 * Demo-mode chat (App Review 2.1(a)): seeded threads, a simulated reply, and
 * every thread action, all on the device. The poll path is driven through the
 * real syncTranscript so the mock answers `?since` the way the screen needs.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  DEMO_REPLY_MS,
  demoCreateThread,
  demoDelete,
  demoListThreads,
  demoRename,
  demoRestore,
  demoSendMessage,
  demoSetModel,
  demoStop,
  demoThreadDetail,
  resetDemoChat,
  setDemoClock,
} from './demoChat';
import { buildTurns, syncTranscript, type HeldTranscript, type HvBlock } from '../util/hvTranscript';
import { mockLinkedWork } from './linkedWork';
import { buildChipView, indexLinkedBuilds } from '../util/linkedWork';
import { chatStatusDot } from '../util/chatStatusDot';

let clock = 1_800_000_000_000;

beforeEach(() => {
  clock = 1_800_000_000_000;
  setDemoClock(() => clock);
  resetDemoChat();
});
afterEach(() => setDemoClock(() => Date.now()));

describe('demoChat', () => {
  it('seeded chats started Builds that show as chips with mixed statuses (#1159)', () => {
    const chips = (id: string) => buildTurns(demoThreadDetail(id).events)
      .flatMap((t) => (t.role === 'agent' ? t.blocks : []))
      .filter((b): b is Extract<HvBlock, { kind: 'build' }> => b.kind === 'build');
    const many = chips('th-1');
    expect(many.map((b) => b.taskId)).toEqual(['a1b2c3', 'd4e5f6', 'publish-demo']);
    const index = indexLinkedBuilds(mockLinkedWork('th-1').items);
    expect(many.map((b) => buildChipView(b.taskId!, index.get(b.taskId!)).tone)).toEqual(['running', 'waiting', 'done']);
    expect(chips('th-board-1').map((b) => b.taskId)).toEqual(['p7q8r9']);
  });


  it('seeds a thread per chat mode (and the one Mission Control links), each with a transcript', () => {
    const list = demoListThreads();
    expect([...new Set(list.map((t) => t.persona))].sort()).toEqual(['', 'board', 'cto']);
    expect(list.map((t) => t.id)).toContain('th-landing-copy');
    for (const t of list) expect(demoThreadDetail(t.id).events.length).toBeGreaterThan(2);
  });

  it('answers ?since with the events after it, overlap first', () => {
    const all = demoThreadDetail('th-1').events;
    const last = all[all.length - 1];
    const tail = demoThreadDetail('th-1', last.seq - 1).events;
    expect(tail).toEqual([last]);
  });

  it('a send runs, then the reply lands on the next poll after it is due', async () => {
    let held: HeldTranscript = { events: [], source: null };
    const read = (since: number) => Promise.resolve(demoThreadDetail('th-1', since));
    held = (await syncTranscript(held, read)).next!;
    const before = held.events.length;

    demoSendMessage('th-1', 'run the tests');
    let poll = await syncTranscript(held, read);
    expect(poll.detail.thread.status).toBe('running');
    held = poll.next ?? held;
    expect(held.events.length).toBe(before + 1); // just the user turn

    clock += DEMO_REPLY_MS;
    poll = await syncTranscript(held, read);
    expect(poll.detail.thread.status).toBe('idle');
    held = poll.next!;
    const reply = held.events.slice(before + 1);
    expect(reply.map((e) => e.type)).toEqual(['tool_call', 'tool_result', 'message']);
    expect(reply[2].text).toMatch(/simulated on your device/);
    // seqs stay strictly increasing, so the next incremental poll stitches on
    const seqs = held.events.map((e) => e.seq);
    expect(seqs).toEqual([...seqs].sort((a, b) => a - b));
    expect(new Set(seqs).size).toBe(seqs.length);
  });

  it('a new chat carries its assistant, model, mode and project, and is answered', () => {
    const t = demoCreateThread({
      message: 'What changed today?\nmore', assistant: 'codex', model: 'gpt-5-codex',
      persona: 'cto', projectId: 'kube-coder',
    });
    expect(t).toMatchObject({ title: 'What changed today?', assistant: 'codex', model: 'gpt-5-codex', persona: 'cto', status: 'running' });
    expect(demoListThreads()[0].id).toBe(t.id); // newest first
    clock += DEMO_REPLY_MS;
    const d = demoThreadDetail(t.id);
    expect(d.thread.status).toBe('idle');
    expect(d.events[d.events.length - 1].text).toMatch(/codex · gpt-5-codex/);
  });

  it('switches model and renames', () => {
    expect(demoSetModel('th-1', 'haiku').model).toBe('haiku');
    expect(demoRename('th-1', 'Release prep').title).toBe('Release prep');
    expect(demoListThreads().find((t) => t.id === 'th-1')).toMatchObject({ model: 'haiku', title: 'Release prep' });
  });

  it('stop cancels the queued reply and says so', () => {
    demoSendMessage('th-1', 'go');
    demoStop('th-1');
    clock += DEMO_REPLY_MS * 2;
    const d = demoThreadDetail('th-1');
    expect(d.thread.status).toBe('idle');
    expect(d.events[d.events.length - 1].text).toMatch(/^Stopped/);
    expect(d.events.some((e) => /simulated on your device/.test(e.text ?? ''))).toBe(false);
  });

  it('delete moves a thread to the trash, restore brings it back', () => {
    demoDelete('th-cto-1');
    expect(demoListThreads().map((t) => t.id)).not.toContain('th-cto-1');
    expect(demoListThreads(true).map((t) => t.id)).toEqual(['th-cto-1']);
    demoRestore('th-cto-1');
    expect(demoListThreads().map((t) => t.id)).toContain('th-cto-1');
    expect(demoListThreads(true)).toEqual([]);
  });

  it("the chat list blinks a thread's dot while its turn runs, and only then (#1124)", () => {
    const blinking = () => demoListThreads().filter((t) => chatStatusDot(t.status).blink).map((t) => t.id);
    expect(blinking()).toEqual([]);
    demoSendMessage('th-1', 'run the tests');
    expect(blinking()).toEqual(['th-1']);
    clock += DEMO_REPLY_MS;
    expect(blinking()).toEqual([]);
  });

  it('an unknown thread is an error, not a crash', () => {
    expect(() => demoThreadDetail('nope')).toThrow(/not found/);
  });
});
