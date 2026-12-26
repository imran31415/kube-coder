import { describe, it, expect } from 'vitest';
import { coerceMemoryRecord, coerceTaskSummary, coerceTaskDetail, safeArray, safeString } from './shape';

describe('safeArray / safeString', () => {
  it('safeArray returns empty array for nullish / wrong-type input', () => {
    expect(safeArray(null)).toEqual([]);
    expect(safeArray(undefined)).toEqual([]);
    expect(safeArray([1, 2, 3])).toEqual([1, 2, 3]);
  });
  it('safeString returns empty string for nullish input', () => {
    expect(safeString(null)).toBe('');
    expect(safeString(undefined)).toBe('');
    expect(safeString('hi')).toBe('hi');
  });
});

describe('coerceMemoryRecord', () => {
  it('fills array/string defaults for omitted fields', () => {
    const r = coerceMemoryRecord({});
    expect(r.tags_list).toEqual([]);
    expect(r.namespace).toBe('');
    expect(r.kind).toBe('semantic');
  });
  it('leaves importance/version/access_count undefined when missing', () => {
    const r = coerceMemoryRecord({});
    expect(r.importance).toBeUndefined();
    expect(r.version).toBeUndefined();
    expect(r.access_count).toBeUndefined();
  });
  it('folds the review columns into one review, or null (#956)', () => {
    expect(coerceMemoryRecord({}).review).toBeNull();
    expect(coerceMemoryRecord({ review_verdict: 'meh' }).review).toBeNull();
    expect(coerceMemoryRecord({
      review_verdict: 'wrong', review_note: 'moved', review_at: 5, review_by: 'task:b-1',
    }).review).toEqual({ verdict: 'wrong', note: 'moved', at: 5, by: 'task:b-1' });
    expect(coerceMemoryRecord({ review_verdict: 'stale' }).review)
      .toEqual({ verdict: 'stale', note: '', at: null, by: '' });
  });
  it('keeps only string stale_refs, [] when absent (#956)', () => {
    expect(coerceMemoryRecord({}).stale_refs).toEqual([]);
    expect(coerceMemoryRecord({ stale_refs: ['/home/dev/a', 3, null] }).stale_refs)
      .toEqual(['/home/dev/a']);
  });
});

describe('coerceTaskDetail', () => {
  it('does NOT let wrong-shaped raw fields override the coerced base', () => {
    // Regression: previous spread order (`...base, ...r`) silently undid
    // every safeString / safeArray coercion for task_id, prompt, status,
    // name, etc. Verify the fix by feeding malformed values.
    const raw = {
      task_id: 42,               // wrong type → must be coerced to ''
      prompt: null,              // wrong type → must be coerced to ''
      status: undefined,         // missing → must default to 'unknown'
      memory_injected: 'not-an-array', // wrong type → must be coerced to []
      workdir: '/home/dev',      // valid → must pass through
      extraServerField: 'ok',    // unknown → must pass through
    };
    const d = coerceTaskDetail(raw);
    expect(d.task_id).toBe('');
    expect(d.prompt).toBe('');
    expect(d.status).toBe('unknown');
    expect(d.memory_injected).toEqual([]);
    expect(d.workdir).toBe('/home/dev');
    expect((d as unknown as Record<string, unknown>).extraServerField).toBe('ok');
  });

  it('honors well-formed values', () => {
    const d = coerceTaskDetail({
      task_id: 'abc',
      prompt: 'hi',
      status: 'running',
      memory_injected: [],
      workdir: '/x',
      session_id: 's',
      assistant: 'claude',
    });
    expect(d.task_id).toBe('abc');
    expect(d.prompt).toBe('hi');
    expect(d.status).toBe('running');
    expect(d.workdir).toBe('/x');
    expect(d.session_id).toBe('s');
    expect(d.assistant).toBe('claude');
  });
});

describe('coerceTaskSummary', () => {
  it('keeps a known waiting_reason', () => {
    for (const reason of ['question', 'trust_dialog', 'undelivered', 'idle']) {
      expect(coerceTaskSummary({ task_id: 't', waiting_reason: reason }).waiting_reason).toBe(reason);
    }
  });

  it('drops an absent or unknown waiting_reason, which then reads as needing you', () => {
    expect('waiting_reason' in coerceTaskSummary({ task_id: 't' })).toBe(false);
    expect(coerceTaskSummary({ task_id: 't', waiting_reason: 'nap' }).waiting_reason).toBeUndefined();
  });

  it('coerces wrong types to safe defaults', () => {
    const s = coerceTaskSummary({ task_id: 42, status: 'oops', memory_injected: 'no' });
    expect(s.task_id).toBe('');
    // 'oops' isn't in the union but we don't fail-hard; renderer can fall through.
    expect(s.status).toBe('oops');
    expect(s.memory_injected).toEqual([]);
  });

  it("keeps an isolated Build's worktree brief and leaves others without one (#701)", () => {
    const plain = coerceTaskSummary({ task_id: 't1' });
    expect('worktree' in plain).toBe(false);
    const iso = coerceTaskSummary({
      task_id: 't2',
      worktree: {
        branch: 'kc/t-2', port: 3101, path: '/home/dev/.worktrees/app/t-2', removed: false,
        stat: { files_changed: 3, insertions: 40, deletions: 2, ahead: 1, dirty: 0, untracked: 1, branch: 'kc/t-2', at: 5 },
      },
    });
    expect(iso.worktree?.branch).toBe('kc/t-2');
    expect(iso.worktree?.stat?.files_changed).toBe(3);
    // task.json (the detail view) records removal as `removed_at`.
    expect(coerceTaskSummary({ worktree: { branch: 'kc/x', removed_at: 99 } }).worktree?.removed).toBe(true);
    expect(coerceTaskSummary({ worktree: { branch: 5, stat: 'nope' } }).worktree)
      .toEqual({ branch: null, port: null, path: null, removed: false, stat: null });
  });

  it('keeps prompt delivery tri-state and the trust-dialog stall (#800)', () => {
    // Not reported yet is NOT the same as "the prompt was lost".
    expect(coerceTaskSummary({ task_id: 't1' }).prompt_delivered).toBeNull();
    expect(coerceTaskSummary({ prompt_delivered: false }).prompt_delivered).toBe(false);
    expect(coerceTaskSummary({ prompt_delivered: true }).prompt_delivered).toBe(true);
    expect(coerceTaskSummary({ prompt_delivered: 'yes' }).prompt_delivered).toBeNull();
    expect(coerceTaskSummary({ task_id: 't1' }).stalled_at_trust_dialog).toBe(false);
    expect(coerceTaskSummary({ stalled_at_trust_dialog: true }).stalled_at_trust_dialog)
      .toBe(true);
  });
});

describe('auth_required on a task (#1142)', () => {
  it('keeps a well-formed payload and drops a malformed one', () => {
    const t = coerceTaskSummary({
      task_id: 't',
      auth_required: { provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', command: 'codex login --device-auth', at: 5, text: 'leak' },
    });
    expect(t.auth_required).toEqual({
      provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', command: 'codex login --device-auth', at: 5,
    });
    expect('auth_required' in coerceTaskSummary({ task_id: 't', auth_required: true })).toBe(false);
    expect('auth_required' in coerceTaskSummary({ task_id: 't', auth_required: { reason: 'expired' } })).toBe(false);
  });
});

describe('#1142 review: what a refused Build needs to run again', () => {
  it("keeps an isolated Build's slug and source folder, and the login-screen flag", () => {
    const d = coerceTaskDetail({
      task_id: 't', status: 'waiting-for-input',
      worktree: { slug: 'issue-7', source_workdir: '/home/dev/app', branch: 'kc/issue-7', path: '/w' },
      auth_required: { provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', login_screen: true },
    });
    expect(d.worktree?.slug).toBe('issue-7');
    expect(d.worktree?.source_workdir).toBe('/home/dev/app');
    expect(d.auth_required?.login_screen).toBe(true);
    const plain = coerceTaskDetail({ task_id: 'u', status: 'waiting-for-input',
      auth_required: { provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings', login_screen: 'yes' } });
    expect(plain.auth_required?.login_screen).toBeUndefined();
  });
});
