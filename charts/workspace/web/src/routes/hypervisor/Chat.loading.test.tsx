import { render, screen, waitFor } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { Chat } from './Chat';
import { HypervisorRoute } from './index';
import {
  activeThreadId,
  closeThread,
  config,
  configError,
  events,
  newChatMode,
  openThread,
  selectedAssistant,
  selectedProject,
  threadLoading,
  threads,
} from '../../store/hypervisor';
import { _resetProjectsForTest } from '../../store/projects';
import { claudeProbed, claudeReady } from '../../store/claude';
import { ctoHandoff } from '../../store/feed';
import { justOnboarded } from '../../store/onboarding';
import { serverMode } from '../../store/server-mode';
import { navigate } from '../../store/router';

const realFetch = globalThis.fetch;
const realMode = serverMode.value;

beforeEach(() => {
  localStorage.clear();
  _resetProjectsForTest();
  closeThread();
  threads.value = [];
  config.value = {
    enabled: true,
    readOnly: false,
    assistants: [{ id: 'claude', label: 'Claude Code', models: ['claude-sonnet-4-6'] }],
    defaultAssistant: 'claude',
    workdir: '/home/dev',
  };
  configError.value = null;
  events.value = [];
  newChatMode.value = '';
  selectedProject.value = '';
  selectedAssistant.value = 'claude';
  ctoHandoff.value = null;
  justOnboarded.value = false;
  claudeReady.value = true;
  claudeProbed.value = true;
  serverMode.value = { ...realMode, readOnly: false, ctoEnabled: true };
  navigate('/hypervisor');
});

afterEach(() => {
  closeThread();
  globalThis.fetch = realFetch;
  serverMode.value = realMode;
  localStorage.clear();
  _resetProjectsForTest();
  navigate('/hypervisor');
});

describe('Chat loading skeletons (no empty flash)', () => {
  it('shows ChatSkeleton instead of EmptyState while openThread fetches transcript', async () => {
    let resolveDetail!: (v: unknown) => void;
    const pendingDetail = new Promise((r) => { resolveDetail = r; });

    globalThis.fetch = vi.fn(async (url: string) => {
      if (String(url).includes('/api/hypervisor/threads/t1')) {
        await pendingDetail;
        return {
          ok: true,
          status: 200,
          headers: { get: () => 'application/json' },
          json: async () => ({
            thread: { id: 't1', title: 'My chat', assistant: 'claude', status: 'idle' },
            events: [
              { seq: 1, ts: 1000, role: 'user', type: 'message', text: 'Hello agent' },
              { seq: 2, ts: 1001, role: 'assistant', type: 'message', text: 'Hi there!' },
            ],
            source: 'session_log',
          }),
        };
      }
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({}),
      };
    }) as unknown as typeof fetch;

    const { container } = render(<Chat />);
    const openPromise = openThread('t1');

    // While transcript fetch is in flight, skeleton renders — never the empty hero.
    await waitFor(() => {
      expect(threadLoading.value).toBe(true);
      expect(container.querySelector('.kc-skel-chat')).not.toBeNull();
    });
    expect(container.querySelector('.hv-welcome-host')).toBeNull();

    // Once the transcript resolves, skeleton disappears and messages render.
    resolveDetail(undefined);
    await openPromise;
    await waitFor(() => {
      expect(threadLoading.value).toBe(false);
      expect(container.querySelector('.kc-skel-chat')).toBeNull();
      expect(screen.getByText('Hello agent')).toBeInTheDocument();
      expect(screen.getByText('Hi there!')).toBeInTheDocument();
    });
  });

  it('shows ChatSkeleton and ThreadListSkeleton on bare cold load until threads resolve', async () => {
    let resolveThreads!: (v: unknown) => void;
    const pendingThreads = new Promise((r) => { resolveThreads = r; });

    globalThis.fetch = vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes('/api/hypervisor/config')) {
        return {
          ok: true, status: 200,
          headers: { get: () => 'application/json' },
          json: async () => ({
            enabled: true,
            assistants: [{ id: 'claude', label: 'Claude Code', models: ['claude-sonnet-4-6'] }],
            defaultAssistant: 'claude',
            workdir: '/home/dev',
          }),
        };
      }
      if (u.endsWith('/api/hypervisor/threads')) {
        await pendingThreads;
        return {
          ok: true, status: 200,
          headers: { get: () => 'application/json' },
          json: async () => ({
            threads: [{ id: 't-last', title: 'Existing chat', assistant: 'claude', status: 'idle', updated_at: 1000 }],
          }),
        };
      }
      if (u.includes('/api/hypervisor/threads/t-last')) {
        return {
          ok: true, status: 200,
          headers: { get: () => 'application/json' },
          json: async () => ({
            thread: { id: 't-last', title: 'Existing chat', assistant: 'claude', status: 'idle' },
            events: [{ seq: 1, ts: 1000, role: 'user', type: 'message', text: 'Restored message' }],
            source: 'session_log',
          }),
        };
      }
      if (u.includes('/api/projects')) {
        return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ projects: [] }) };
      }
      if (u.includes('/api/workspace/dirs')) {
        return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ dirs: [] }) };
      }
      return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ subscriptions: {}, claude_ready: true }) };
    }) as unknown as typeof fetch;

    const { container } = render(<HypervisorRoute />);

    // Cold boot: skeleton placeholders shown, NOT the empty welcome or "No active chats".
    expect(container.querySelector('.kc-skel-chat')).not.toBeNull();
    expect(container.querySelector('.kc-skel-threads')).not.toBeNull();
    expect(screen.queryByText(/No active chats/)).toBeNull();
    expect(container.querySelector('.hv-welcome-host')).toBeNull();

    // Threads arrive → restores last chat seamlessly into the transcript.
    resolveThreads(undefined);
    await waitFor(() => {
      expect(activeThreadId.value).toBe('t-last');
      expect(screen.getByText('Restored message')).toBeInTheDocument();
    });
    expect(container.querySelector('.kc-skel-chat')).toBeNull();
    expect(container.querySelector('.kc-skel-threads')).toBeNull();
  });
});
