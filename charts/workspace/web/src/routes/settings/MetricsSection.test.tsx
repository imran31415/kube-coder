import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, vi } from 'vitest';
import type { AppEntry } from '../../api/apps';
import type { TaskSummary } from '../../api/tasks';

// Keep the real signals but neuter the pollers so the effect doesn't hit the
// network during the test.
vi.mock('../../store/metrics', async (orig) => ({
  ...(await orig<typeof import('../../store/metrics')>()),
  startMetricsPolling: vi.fn(),
  refreshMetrics: vi.fn(),
}));

const killed: string[] = [];
const opened: string[] = [];
vi.mock('../../store/tasks', async (orig) => ({
  ...(await orig<typeof import('../../store/tasks')>()),
  startTaskPolling: vi.fn(),
  killTask: (id: string) => {
    killed.push(id);
    return Promise.resolve();
  },
  selectTask: (id: string | null) => {
    if (id) opened.push(id);
  },
}));

let apps: AppEntry[] = [];
vi.mock('../../api/apps', async (orig) => ({
  ...(await orig<typeof import('../../api/apps')>()),
  listApps: () => Promise.resolve({ apps, unavailable_reason: null, auth_mode: 'oauth2' }),
}));

import { MetricsSection } from './MetricsSection';
import { metrics, health } from '../../store/metrics';
import { tasks } from '../../store/tasks';
import { serverMode } from '../../store/server-mode';

function task(over: Partial<TaskSummary>): TaskSummary {
  return {
    task_id: 't1',
    name: null,
    prompt: 'do a thing',
    status: 'running',
    created_at: 0,
    finished_at: null,
    source: 'cli',
    kind: 'claude',
    ...over,
  };
}

describe('MetricsSection', () => {
  beforeEach(() => {
    killed.length = 0;
    opened.length = 0;
    apps = [];
    metrics.value = null;
    health.value = null;
    tasks.value = [];
    // Writable deploy so MutatorOnly renders the Stop button.
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('lists running builds/chats and hides finished ones', async () => {
    tasks.value = [
      task({ task_id: 'run-1', name: 'Build the app', status: 'running' }),
      task({ task_id: 'wait-1', prompt: 'Awaiting review', status: 'waiting-for-input' }),
      task({ task_id: 'done-1', name: 'Old task', status: 'completed' }),
    ];
    render(<MetricsSection />);
    expect(await screen.findByText('Build the app')).toBeInTheDocument();
    expect(screen.getByText('Awaiting review')).toBeInTheDocument();
    expect(screen.getByText('waiting')).toBeInTheDocument();
    expect(screen.queryByText('Old task')).not.toBeInTheDocument();
  });

  it('opens a running task via selectTask', async () => {
    tasks.value = [task({ task_id: 'run-1', name: 'Build the app' })];
    render(<MetricsSection />);
    const openBtn = (await screen.findAllByText('Open'))[0];
    fireEvent.click(openBtn);
    expect(opened).toContain('run-1');
  });

  it('confirms before killing a running task', async () => {
    tasks.value = [task({ task_id: 'run-1', name: 'Build the app' })];
    render(<MetricsSection />);
    await screen.findByText('Build the app');
    fireEvent.click(screen.getByLabelText('Stop this session'));
    // ConfirmDialog appears; the kill only fires on confirm.
    expect(killed).toHaveLength(0);
    fireEvent.click(screen.getByText('Stop'));
    await waitFor(() => expect(killed).toContain('run-1'));
  });

  it('lists only listening ports and shows an empty state otherwise', async () => {
    apps = [
      { port: 3000, name: 'Dev server', pinned: true, status: 'running', strip_prefix: false, addr: '127.0.0.1' },
      { port: 8081, name: '', pinned: false, status: 'stopped', strip_prefix: false, addr: '0.0.0.0' },
    ];
    render(<MetricsSection />);
    expect(await screen.findByText('Dev server')).toBeInTheDocument();
    expect(screen.getByText(':3000')).toBeInTheDocument();
    // The 'stopped' pin is filtered out.
    expect(screen.queryByText(':8081')).not.toBeInTheDocument();
    expect(screen.getByText('No builds or chats are running right now.')).toBeInTheDocument();
  });
});

// Product usage card (#363).
const PRODUCT = {
  chats: { total: 14, active: 2 },
  tokens: { total: 1284500, input: 900000, output: 384500, per_session_avg: 107042 },
  skills: { invocations_by_name: { 'kc-preflight': 9, graphify: 6, worktree: 3 } },
  memory: {
    recall_count_by_key: [
      { namespace: 'project.kube-coder', key: 'first-win-gap-map', count: 23 },
      { namespace: 'user', key: 'pronouns', count: 11 },
    ],
  },
};

function sys(over: Record<string, unknown> = {}) {
  return {
    cpu: { usage_percent: 12, cores: 8 },
    memory: { total_mb: 16000, used_mb: 6400, available_mb: 9600, percent: 40 },
    disk: { total_gb: 100, used_gb: 38, available_gb: 62, percent: 38, path: '/home/dev' },
    alerts: [],
    timestamp: 0,
    ...over,
  };
}

describe('MetricsSection — Product usage card (#363)', () => {
  beforeEach(() => {
    apps = [];
    tasks.value = [];
    health.value = null;
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('renders chats, top skills, and most-recalled memory', () => {
    metrics.value = sys({ product: PRODUCT }) as never;
    render(<MetricsSection />);
    expect(screen.getByText('Product usage')).toBeInTheDocument();
    expect(screen.getByText('14')).toBeInTheDocument();          // chats total
    expect(screen.getByText(/2 active/)).toBeInTheDocument();
    // Highest-count skill first, rendered with the slash prefix.
    expect(screen.getByText('/kc-preflight')).toBeInTheDocument();
    expect(screen.getByText('project.kube-coder/first-win-gap-map')).toBeInTheDocument();
    // 'memory' here is explicitly the knowledge store, not RAM.
    expect(document.body.innerHTML).toContain('knowledge store');
  });

  it('meters upload storage against its cap (#556)', () => {
    metrics.value = sys({
      uploads: { used_bytes: 1610612736, quota_bytes: 2147483648, available_bytes: 536870912, percent: 75 },
    }) as never;
    render(<MetricsSection />);
    expect(screen.getByRole('progressbar', { name: 'Uploads' })).toHaveAttribute('aria-valuenow', '75');
    expect(screen.getByText(/1\.5 GB \/ 2\.0 GB of attachments/)).toBeInTheDocument();
  });

  it('has no uploads meter without a cap or on an older pod (#556)', () => {
    metrics.value = sys({
      uploads: { used_bytes: 5, quota_bytes: 0, available_bytes: null, percent: 0 },
    }) as never;
    const { unmount } = render(<MetricsSection />);
    expect(screen.queryByRole('progressbar', { name: 'Uploads' })).not.toBeInTheDocument();
    unmount();
    metrics.value = sys() as never;
    render(<MetricsSection />);
    expect(screen.queryByRole('progressbar', { name: 'Uploads' })).not.toBeInTheDocument();
  });

  it('is absent when the pod omits product (backward compatible)', () => {
    metrics.value = sys() as never;   // no product key
    render(<MetricsSection />);
    expect(screen.queryByText('Product usage')).not.toBeInTheDocument();
    expect(screen.getByText('System metrics')).toBeInTheDocument();
  });

  it('shows empty states when product data is all zero/empty', () => {
    metrics.value = sys({
      product: {
        chats: { total: 0, active: 0 },
        tokens: { total: 0, input: 0, output: 0, per_session_avg: 0 },
        skills: { invocations_by_name: {} },
        memory: { recall_count_by_key: [] },
      },
    }) as never;
    render(<MetricsSection />);
    expect(screen.getByText('Product usage')).toBeInTheDocument();
    expect(screen.getByText('No skill invocations yet.')).toBeInTheDocument();
    expect(screen.getByText('No memory recalls yet.')).toBeInTheDocument();
  });

  it('uses tokens.all (chats + builds), shows estimated spend, and renders honest coverage (#573)', () => {
    metrics.value = sys({
      product: {
        ...PRODUCT,
        tokens: {
          ...PRODUCT.tokens,
          schema: 2,
          threads: {
            input: 100000, cache_read: 0, cache_write: 0, output: 20000,
            legacy_input_combined: 0, priceable_total: 120000, total: 120000,
            records: 2, by_model: {}, sessions: 2,
          },
          builds: {
            input: 200000, cache_read: 1000000, cache_write: 0, output: 50000,
            legacy_input_combined: 0, priceable_total: 1250000, total: 1250000,
            records: 5, by_model: {}, tasks: 1,
          },
          all: {
            input: 300000, cache_read: 1000000, cache_write: 0, output: 70000,
            legacy_input_combined: 0, priceable_total: 1370000, total: 1370000,
            records: 7, by_model: {}, sessions: 2, tasks: 1,
          },
          coverage: {
            measured_assistants: ['claude'],
            thread_measured_assistants: ['antigravity', 'claude'],
            threads: { measured: 2, not_instrumented: 1, no_session_id: 0 },
            builds: { measured: 1, not_instrumented: 2, no_session_id: 1 },
          },
          cost: {
            is_estimate: true,
            currency: 'USD',
            prices_as_of: '2026-12-19',
            source: 'values',
            estimated_usd: 3.35,
            estimated_microdollars: 3350000,
            by_class_usd: { input: 1.3, cache_read: 0.5, cache_write: 0, output: 1.55 },
            priced_tokens: 1369500,
            unpriced_tokens: 500,
            legacy_unpriced_tokens: 0,
            unpriced_models: ['mystery-llm'],
            threads: {
              is_estimate: true, currency: 'USD', estimated_usd: 0.6, estimated_microdollars: 600000,
              by_class_usd: { input: 0.3, cache_read: 0, cache_write: 0, output: 0.3 },
              by_model: {}, priced_tokens: 120000, unpriced_tokens: 0,
              legacy_unpriced_tokens: 0, unpriced_models: [], prices_as_of: '2026-12-19', source: 'values',
            },
            builds: {
              is_estimate: true, currency: 'USD', estimated_usd: 2.75, estimated_microdollars: 2750000,
              by_class_usd: { input: 1.0, cache_read: 0.5, cache_write: 0, output: 1.25 },
              by_model: {}, priced_tokens: 1249500, unpriced_tokens: 500,
              legacy_unpriced_tokens: 0, unpriced_models: ['mystery-llm'], prices_as_of: '2026-12-19', source: 'values',
            },
            all: {
              is_estimate: true, currency: 'USD', estimated_usd: 3.35, estimated_microdollars: 3350000,
              by_class_usd: { input: 1.3, cache_read: 0.5, cache_write: 0, output: 1.55 },
              by_model: {}, priced_tokens: 1369500, unpriced_tokens: 500,
              legacy_unpriced_tokens: 0, unpriced_models: ['mystery-llm'], prices_as_of: '2026-12-19', source: 'values',
            },
          },
        },
      },
    }) as never;
    render(<MetricsSection />);
    // Shows combined total (1,370,000), not thread-only tokens.total (1,284,500).
    expect(screen.getByText('1,370,000')).toBeInTheDocument();
    expect(screen.queryByText('1,284,500')).not.toBeInTheDocument();
    expect(screen.getByText(/120,000 chats · 1,250,000 builds/)).toBeInTheDocument();
    // Shows estimated spend clearly labelled as an estimate.
    expect(screen.getByText('$3.35')).toBeInTheDocument();
    expect(screen.getByText('est. spend')).toBeInTheDocument();
    // Coverage & estimate caption states prices_as_of, measured assistants,
    // uninstrumented count (1 + 2 = 3), missing session id (1), and unpriced tokens.
    expect(screen.getByText(/prices as of 2026-12-19/)).toBeInTheDocument();
    expect(screen.getByText(/Claude measured \(Antigravity chats only\)/)).toBeInTheDocument();
    expect(screen.getByText(/3 uninstrumented/)).toBeInTheDocument();
    expect(screen.getByText(/1 missing session id/)).toBeInTheDocument();
    expect(screen.getByText(/500 tokens unpriced \(mystery-llm\)/)).toBeInTheDocument();
  });
});
