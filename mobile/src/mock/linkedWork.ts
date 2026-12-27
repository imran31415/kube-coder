import type { LinkedItem, LinkedWorkResponse } from '../api/types';
import { counts } from '../util/linkedWork';

/**
 * Demo mode's Linked work (#1157). The seeded "Ship the chart change" chat
 * started a little of everything; the task ids are mockTasks' so each Build
 * row opens a populated Build screen, and the board item is mockBoardReview's.
 */
function items(nowSec: number): LinkedItem[] {
  const build = {
    kind: 'build' as const, assistant: 'claude', model: 'opus', worktree: '',
    waiting_reason: '', watched: false, pr: null, linked_by: 'origin' as const,
    failed: false, ended_at: null,
  };
  return [
    {
      ...build, id: 'build:d4e5f6', task_id: 'd4e5f6', title: 'Refactor the auth middleware to share the Bearer-token check',
      status: 'waiting-for-input', phase: 'waiting', created_at: nowSec - 600, branch: '', watched: true,
    },
    {
      ...build, id: 'build:a1b2c3', task_id: 'a1b2c3', title: 'Add a /healthz endpoint to server.py and a unit test for it',
      status: 'running', phase: 'running', created_at: nowSec - 90, branch: 'kc/t-a1b2c3', watched: true,
    },
    {
      kind: 'factory_run', id: 'factory_run:run-demo-1', run_id: 'run-demo-1', board_id: 'acme-jira',
      board_name: 'Acme — Support', title: 'Refund not received', status: 'running', phase: 'running',
      failed: false, counts: { working: 1 }, created_at: nowSec - 300, ended_at: null, watched: true,
      linked_by: 'origin', pr: null,
      items: [{ id: '812', key: 'SUP-812', title: 'Refund not received', state: 'working', task_id: 'a1b2c3', pr: null }],
    },
    {
      ...build, id: 'build:publish-demo', task_id: 'publish-demo', title: 'Review a completed Build and open a PR',
      status: 'completed', phase: 'done', created_at: nowSec - 3600, ended_at: nowSec - 1800, branch: 'kc/health-check',
      pr: { number: 1187, url: 'https://github.com/example/health-check/pull/1187', repo: 'example/health-check' },
    },
    {
      kind: 'watcher', id: 'watcher:w-demo-ci', watcher_id: 'w-demo-ci', watcher_kind: 'command',
      title: 'Tell me when CI on the chart PR goes green', target: 'gh pr checks 1187 --required',
      note: 'Tell me when CI on the chart PR goes green', state: 'delivered', phase: 'done', failed: false,
      outcome: 'command exited 0', created_at: nowSec - 1700, ended_at: nowSec - 1200,
      expires_at: nowSec + 1900, fired_at: nowSec - 1210, delivered_turn: true, timed_out: false,
    },
    {
      ...build, id: 'build:j1k2l3', task_id: 'j1k2l3', title: 'Bump the Helm chart version and regenerate the README table',
      status: 'completed', phase: 'done', created_at: nowSec - 3 * 86400, ended_at: nowSec - 3 * 86400 + 400, branch: '',
    },
  ];
}

/** "Triage KC-214" dispatched one Build: the single-item header. */
function single(nowSec: number): LinkedItem[] {
  return [{
    kind: 'build', id: 'build:p7q8r9', task_id: 'p7q8r9',
    title: 'Polish the onboarding animation and add haptics to the connect button',
    status: 'running', phase: 'running', failed: false, created_at: nowSec - 240, ended_at: null,
    assistant: 'ante', model: '', branch: '', worktree: '', waiting_reason: '', watched: true,
    pr: null, linked_by: 'origin',
  }];
}

/** Pinned once per load: a poll that rebuilt every timestamp from the clock
 *  would hand back a "changed" answer each time and re-render (#833). */
const BASE_SEC = Math.floor(Date.now() / 1000);

export function mockLinkedWork(threadId: string): LinkedWorkResponse {
  const now = BASE_SEC;
  const list = threadId === 'th-1' ? items(now) : threadId === 'th-board-1' ? single(now) : [];
  return { thread_id: threadId, items: list, counts: counts(list) };
}
