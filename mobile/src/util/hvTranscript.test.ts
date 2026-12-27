import { describe, it, expect } from 'vitest';
import type { HvEvent } from '../api/types';
import {
  buildTaskId,
  buildTurns,
  turnCopyText,
  groupActivity,
  turnWindow,
  TURN_WINDOW,
  TURN_WINDOW_STEP,
  type HvBlock,
  type HvRenderBlock,
} from './hvTranscript';

it('renders an actionable authentication label only for provider auth errors', () => {
  const event = { seq: 1, ts: 1, role: 'system' as const, type: 'error' as const, text: '401 Unauthorized' };
  expect(buildTurns([{ ...event, auth_required: true }])).toEqual([
    { role: 'agent', blocks: [{ kind: 'activity', label: 'Authentication required', detail: event.text, error: true, authRequired: true }] },
  ]);
  expect(buildTurns([{ ...event, text: 'codex exited with code 2' }])).toEqual([
    { role: 'agent', blocks: [{ kind: 'activity', label: 'Error', detail: 'codex exited with code 2', error: true }] },
  ]);
});

describe('turnWindow (mobile)', () => {
  it('keeps one recovery card per turn and preserves provider setup diagnostics', () => {
    const event = { seq: 1, ts: 1, role: 'system' as const, type: 'error' as const, setup_required: true, text: 'Provider unavailable' };
    expect(buildTurns([event, { ...event, seq: 2, text: 'Fallback failed' }])).toEqual([
      { role: 'agent', blocks: [{ kind: 'activity', label: 'Agent setup required', detail: 'Provider unavailable\nFallback failed', error: true, authRequired: true }] },
    ]);
  });
  it('hides nothing when the thread fits in the window', () => {
    expect(turnWindow(0, TURN_WINDOW)).toEqual({ start: 0, hidden: 0 });
    expect(turnWindow(TURN_WINDOW, TURN_WINDOW)).toEqual({ start: 0, hidden: 0 });
  });

  it('renders only the tail once the thread exceeds the window', () => {
    const total = TURN_WINDOW + 9;
    expect(turnWindow(total, TURN_WINDOW)).toEqual({ start: 9, hidden: 9 });
  });

  it('reveals another page when visible grows by a step', () => {
    const total = TURN_WINDOW * 3;
    const next = turnWindow(total, TURN_WINDOW + TURN_WINDOW_STEP);
    expect(next.hidden).toBe(total - TURN_WINDOW - TURN_WINDOW_STEP);
  });

  it('never overshoots the total and clamps a tiny visible up to the floor', () => {
    expect(turnWindow(10, 999)).toEqual({ start: 0, hidden: 0 });
    expect(turnWindow(TURN_WINDOW + 4, 1)).toEqual({ start: 4, hidden: 4 });
  });
});

describe('groupActivity (mobile, #546)', () => {
  const act = (label: string, detail = '', error?: boolean): HvBlock => ({
    kind: 'activity',
    label,
    detail,
    ...(error ? { error: true } : {}),
  });

  it('is a no-op for an empty list and for turns with no activity', () => {
    expect(groupActivity([])).toEqual([]);
    const prose: HvBlock[] = [{ kind: 'prose', text: 'hi' }, { kind: 'embed', port: 3000 }];
    expect(groupActivity(prose)).toEqual(prose);
  });

  it('leaves a run shorter than GROUP_MIN untouched', () => {
    const blocks: HvBlock[] = [act('Ran command', 'ls'), act('Ran command', 'pwd')];
    expect(groupActivity(blocks)).toEqual(blocks);
  });

  it('folds a run of GROUP_MIN+ into one group, preserving order', () => {
    const blocks: HvBlock[] = [act('Ran command', 'a'), act('Ran command', 'b'), act('Ran command', 'c')];
    const out = groupActivity(blocks);
    expect(out).toHaveLength(1);
    const g = out[0] as Extract<HvRenderBlock, { kind: 'activity_group' }>;
    expect(g.kind).toBe('activity_group');
    expect(g.label).toBe('Ran 3 commands');
    expect(g.errors).toBe(0);
    expect(g.items.map((b) => b.detail)).toEqual(['a', 'b', 'c']);
  });

  it('breaks the run on prose and keeps narrative order', () => {
    const blocks: HvBlock[] = [
      act('Ran command', 'a'),
      act('Ran command', 'b'),
      act('Ran command', 'c'),
      { kind: 'prose', text: 'now the answer' },
      act('Read file', 'x'),
      act('Read file', 'y'),
      act('Read file', 'z'),
      act('Read file', 'w'),
    ];
    const out = groupActivity(blocks);
    expect(out.map((b) => b.kind)).toEqual(['activity_group', 'prose', 'activity_group']);
    expect((out[0] as { label: string }).label).toBe('Ran 3 commands');
    expect((out[2] as { label: string }).label).toBe('Read 4 files');
  });

  it('pluralises known labels and falls back to ×N for unknown (MCP) ones', () => {
    const label = (l: string, n: number) =>
      (groupActivity(Array.from({ length: n }, () => act(l)))[0] as { label: string }).label;
    expect(label('Wrote file', 3)).toBe('Wrote 3 files');
    expect(label('Edited file', 5)).toBe('Edited 5 files');
    expect(label('Searched', 4)).toBe('Searched 4 times');
    expect(label('Ran a task', 3)).toBe('Ran 3 tasks');
    expect(label('Fetched a page', 3)).toBe('Fetched 3 pages');
    expect(label('show app preview', 4)).toBe('show app preview ×4');
  });

  it('summarises a mixed run as "Ran N tools"', () => {
    const blocks: HvBlock[] = [act('Ran command'), act('Read file'), act('Edited file')];
    expect((groupActivity(blocks)[0] as { label: string }).label).toBe('Ran 3 tools');
  });

  it('counts failures and never hides them', () => {
    const blocks: HvBlock[] = [act('Ran command', 'a'), act('Ran command', 'b', true), act('Ran command', 'c')];
    const g = groupActivity(blocks)[0] as Extract<HvRenderBlock, { kind: 'activity_group' }>;
    expect(g.errors).toBe(1);
    expect(g.label).toBe('Ran 3 commands · 1 failed');
  });
});

describe('Build chips (mobile, #1159)', () => {
  const ev = (p: Partial<HvEvent> & Pick<HvEvent, 'role' | 'type'>, seq: number): HvEvent =>
    ({ seq, ts: seq, ...p }) as HvEvent;
  const call = (id: string, seq: number, name = 'mcp__dashboard__create_task') =>
    ev({ role: 'assistant', type: 'tool_call', tool_id: id, tool: { name, input: { prompt: 'Add dark mode' } } }, seq);
  const result = (id: string, seq: number, text: string, is_error = false) =>
    ev({ role: 'system', type: 'tool_result', tool_use_id: id, text, is_error }, seq);
  const blocksOf = (events: HvEvent[]): HvBlock[] => {
    const t = buildTurns(events);
    if (t[0].role !== 'agent') throw new Error('expected an agent turn');
    return t[0].blocks;
  };

  it('a create_task call with its result is a Build block naming the task', () => {
    const meta = JSON.stringify({ task_id: '1798406661-bac64ae8', status: 'running' }, null, 2);
    expect(blocksOf([call('c1', 1), result('c1', 2, meta)])).toEqual([
      { kind: 'build', toolId: 'c1', taskId: '1798406661-bac64ae8' },
    ]);
  });

  it('a call whose result has not arrived yet is a starting Build block while its turn runs', () => {
    expect(buildTurns([call('c1', 1)], { running: true })).toEqual([
      { role: 'agent', blocks: [{ kind: 'build', toolId: 'c1' }] },
    ]);
  });

  it('a call that can no longer get a result falls back to the plain row', () => {
    const plain = { kind: 'activity', label: 'create task', detail: JSON.stringify({ prompt: 'Add dark mode' }, null, 2) };
    // Stopped or restarted mid-call: the last turn, but the thread is idle.
    expect(buildTurns([call('c1', 1)], { running: false })).toEqual([{ role: 'agent', blocks: [plain] }]);
    expect(buildTurns([call('c1', 1)])).toEqual([{ role: 'agent', blocks: [plain] }]);
    // An earlier turn never gets its result, even while a later one runs.
    const turns = buildTurns([call('c1', 1), ev({ role: 'user', type: 'message', text: 'next' }, 2), call('c2', 3)], { running: true });
    expect(turns[0]).toEqual({ role: 'agent', blocks: [plain] });
    expect(turns[2]).toEqual({ role: 'agent', blocks: [{ kind: 'build', toolId: 'c2' }] });
  });

  it('an error result keeps the plain error row', () => {
    const blocks = blocksOf([call('c1', 1), result('c1', 2, 'HTTP 429: at capacity', true)]);
    expect(blocks).toHaveLength(1);
    expect(blocks[0]).toMatchObject({ kind: 'activity', label: 'create task', error: true });
    expect((blocks[0] as { detail: string }).detail).toContain('HTTP 429');
  });

  it('a result that does not parse falls back to the plain row and never throws', () => {
    for (const text of ['not json', '{"task_id": 42}', '[1]', '{"task_id":"a/b"}', '', 'null']) {
      const blocks = blocksOf([call('c1', 1), result('c1', 2, text)]);
      expect(blocks).toHaveLength(1);
      expect(blocks[0]).toMatchObject({ kind: 'activity', label: 'create task' });
      expect((blocks[0] as { error?: boolean }).error).toBeUndefined();
    }
  });

  it('a result the dashboard MCP clipped mid-JSON still names its task', () => {
    const long = JSON.stringify({ task_id: '1798406661-aaaa0001', prompt: 'p'.repeat(9000) }, null, 2);
    expect(buildTaskId(long.slice(0, 8000) + '\n… (truncated)')).toBe('1798406661-aaaa0001');
  });

  it('rejects a task id that is not a plain name, so /tasks/.. can never be built (#1159)', () => {
    for (const id of ['.', '..', '-rf', '_x', '.hidden']) {
      expect(buildTaskId(JSON.stringify({ task_id: id }))).toBeNull();
      // The clipped-result path too.
      expect(buildTaskId(`{\n  "task_id": "${id}",\n  "prompt": "x`)).toBeNull();
    }
    expect(buildTaskId('{"task_id":"1798406661-bac64ae8"}')).toBe('1798406661-bac64ae8');
    expect(buildTaskId('{"task_id":"a.b-c_d"}')).toBe('a.b-c_d');
  });

  it('a spawn_agent call is a Build block too, and results pair by tool_use_id', () => {
    const blocks = blocksOf([
      call('c1', 1),
      call('s1', 2, 'mcp__agent-orchestrator__spawn_agent'),
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'b1', tool: { name: 'Bash', input: { command: 'ls' } } }, 3),
      result('s1', 4, '{"task_id":"t-2"}'),
      result('b1', 5, 'README.md'),
      result('c1', 6, '{"task_id":"t-1"}'),
    ]);
    expect(blocks[0]).toEqual({ kind: 'build', toolId: 'c1', taskId: 't-1' });
    expect(blocks[1]).toEqual({ kind: 'build', toolId: 's1', taskId: 't-2' });
    expect(blocks[2]).toMatchObject({ kind: 'activity', label: 'Ran command' });
    expect((blocks[2] as { detail: string }).detail).toContain('README.md');
  });

  it('a call with no tool_id stays a plain row; a Build block is not prose', () => {
    const blocks = blocksOf([
      ev({ role: 'assistant', type: 'tool_call', tool: { name: 'mcp__dashboard__create_task', input: { prompt: 'x' } } }, 1),
      call('c1', 2, 'mcp__dashboard__create_task'),
      ev({ role: 'system', type: 'tool_result', tool_use_id: 'c1', text: '{"task_id":"t-1"}' }, 3),
    ]);
    expect(blocks[0]).toMatchObject({ kind: 'activity', label: 'create task' });
    expect(groupActivity(blocks).map((b) => b.kind)).toEqual(['activity', 'build']);
    expect(turnCopyText(blocks)).toBe('');
  });
});
