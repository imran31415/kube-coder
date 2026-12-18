import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { HypervisorRoute } from './index';
import { activeThreadId, closeThread, threads as threadStore } from '../../store/hypervisor';
import { _resetProjectsForTest } from '../../store/projects';
import { navigate } from '../../store/router';
import { WIDE_CHAT_KEY, reloadWideChat } from './chatWidth';

/**
 * "Full-width chat" lives in the chat settings panel. It lifts the ~900px
 * reading measure by flagging the route root (data-chat-wide), which the CSS
 * reads; the choice persists per browser and defaults off.
 */

const NOW_SEC = Math.floor(Date.now() / 1000);

function payloadFor(url: string): unknown {
  if (url.includes('/api/hypervisor/config')) {
    return {
      enabled: true,
      assistants: [{ id: 'claude', label: 'Claude Code', models: ['default'] }],
      defaultAssistant: 'claude',
      workdir: '/home/dev',
    };
  }
  if (url.includes('/api/hypervisor/threads')) {
    return {
      threads: [
        { id: 'a', title: 'wide tables', assistant: 'claude', status: 'idle', created_at: NOW_SEC, updated_at: NOW_SEC },
      ],
    };
  }
  if (url.includes('/brief')) return null;
  if (url.includes('/api/projects')) return { projects: [] };
  if (url.includes('/api/workspace/dirs')) return { dirs: [] };
  return {};
}

const realFetch = globalThis.fetch;

beforeEach(() => {
  localStorage.clear();
  reloadWideChat();
  _resetProjectsForTest();
  threadStore.value = [];
  navigate('/hypervisor');
  globalThis.fetch = vi.fn(async (url: string) => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => payloadFor(String(url)),
  })) as unknown as typeof fetch;
});

afterEach(() => {
  cleanup();
  globalThis.fetch = realFetch;
  localStorage.clear();
  reloadWideChat();
  closeThread();
  _resetProjectsForTest();
  navigate('/hypervisor');
});

async function openChatSettings() {
  navigate('/hypervisor/a');
  await waitFor(() => expect(activeThreadId.value).toBe('a'));
  const btn = await screen.findByRole('button', { name: 'Chat settings' });
  if (btn.getAttribute('aria-expanded') !== 'true') fireEvent.click(btn);
  return (await screen.findByText('Full-width chat')).closest('label')!.querySelector('input')!;
}

describe('Full-width chat setting', () => {
  it('is off by default and toggles the route flag + stored preference', async () => {
    const { container } = render(<HypervisorRoute />);
    const root = container.querySelector('.route-hypervisor')!;
    const toggle = await openChatSettings();

    expect(toggle.checked).toBe(false);
    expect(root.getAttribute('data-chat-wide')).toBe('false');

    fireEvent.click(toggle);
    await waitFor(() => expect(root.getAttribute('data-chat-wide')).toBe('true'));
    expect(localStorage.getItem(WIDE_CHAT_KEY)).toBe('1');

    fireEvent.click(toggle);
    await waitFor(() => expect(root.getAttribute('data-chat-wide')).toBe('false'));
    expect(localStorage.getItem(WIDE_CHAT_KEY)).toBe('0');
  });

  it('restores a stored "on" choice', async () => {
    localStorage.setItem(WIDE_CHAT_KEY, '1');
    reloadWideChat();
    const { container } = render(<HypervisorRoute />);
    const toggle = await openChatSettings();
    expect(toggle.checked).toBe(true);
    expect(container.querySelector('.route-hypervisor')!.getAttribute('data-chat-wide')).toBe('true');
  });
});
