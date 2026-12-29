import { render, fireEvent, waitFor } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { Chat } from './Chat';
import { events, activeThreadId, activeStatus, sending, config } from '../../store/hypervisor';
import { currentPath, currentSearch } from '../../store/router';
import type { HvEvent } from './transcript';

// show_file cards (#940 follow-up): every card can open the file's place in
// Files; a card that can't preview its file makes "Open in Files" the main
// action and Download the second.

const realFetch = globalThis.fetch;
// happy-dom's IntersectionObserver never calls back, which would keep the
// lazily mounted card a placeholder; without one, LazyBlock mounts eagerly.
const realIO = globalThis.IntersectionObserver;
const requested: string[] = [];

function previewAnswer(url: string): unknown {
  if (url.includes('note.md')) {
    return { kind: 'text', path: 'jobs/note.md', mime: 'text/markdown', size: 10, content: '# Note\n\nhello', truncated: false };
  }
  return { kind: 'binary', path: 'jobs/resume.docx', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', size: 9000, reason: 'binary' };
}

function showFile(path: string): HvEvent[] {
  return [
    { seq: 1, ts: 1, role: 'user', type: 'message', text: 'show me' },
    { seq: 2, ts: 2, role: 'assistant', type: 'tool_call', tool_id: 'f1', tool: { name: 'mcp__dashboard__show_file', input: { path } } },
  ];
}

beforeEach(() => {
  requested.length = 0;
  // @ts-expect-error -- removed so LazyBlock takes its no-observer path
  delete globalThis.IntersectionObserver;
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    requested.push(url);
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => (url.includes('/api/files/preview') ? previewAnswer(url) : {}),
    };
  }) as unknown as typeof fetch;
  config.value = { enabled: true, defaultAssistant: 'claude', workdir: '/home/dev', readOnly: false, assistants: [] };
  activeThreadId.value = 't1';
  activeStatus.value = 'idle';
  sending.value = false;
  window.history.replaceState({}, '', '/hypervisor');
  currentPath.value = '/hypervisor';
  currentSearch.value = '';
});

afterEach(() => {
  globalThis.fetch = realFetch;
  globalThis.IntersectionObserver = realIO;
  events.value = [];
  activeThreadId.value = null;
  config.value = null;
});

describe('Chat file card', () => {
  it('offers Open in Files next to Download for a file it previews', async () => {
    events.value = showFile('jobs/note.md');
    const { container, findByText } = render(<Chat />);
    await findByText('hello');
    const buttons = Array.from(container.querySelectorAll('.hv-file-head button')).map((b) => b.textContent?.trim());
    expect(buttons).toEqual(['Open in Files', 'Download']);
    fireEvent.click(container.querySelector('.hv-file-head button') as HTMLElement);
    expect(currentPath.value).toBe('/files');
    expect(currentSearch.value).toBe('?path=jobs/note.md');
  });

  it('points to Files first for a file it cannot preview', async () => {
    events.value = showFile('jobs/resume.docx');
    const { container, findByText } = render(<Chat />);
    await findByText('This file can’t be previewed here.');
    const actions = Array.from(container.querySelectorAll('.hv-file-nopreview button'));
    expect(actions.map((b) => b.textContent?.trim())).toEqual(['Open in Files', 'Download']);
    expect(actions[0].className).toBe('hv-file-primary');
    // The actions live in the body, not twice.
    expect(container.querySelectorAll('.hv-file-head button')).toHaveLength(0);
    fireEvent.click(actions[0]);
    expect(currentSearch.value).toBe('?path=jobs/resume.docx');
  });

  it('accepts an absolute /home/dev path from the agent', async () => {
    events.value = showFile('/home/dev/jobs/note.md');
    const { findByText } = render(<Chat />);
    await findByText('hello');
    await waitFor(() => expect(requested.some((u) => u.includes('/api/files/preview?path=jobs%2Fnote.md'))).toBe(true));
  });
});
