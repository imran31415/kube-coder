import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HypervisorRoute } from './index';
import {
  activeStatus,
  activeThreadId,
  closeThread,
  config,
  newChatMode,
  selectedAssistant,
  selectedEffort,
  selectedModel,
  selectedProject,
  selectedWorkdir,
  threads as threadStore,
} from '../../store/hypervisor';
import { _resetProjectsForTest } from '../../store/projects';
import { navigate } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import type { Project } from '../../api/projects';
import type { HypervisorThread } from '../../api/hypervisor';

/**
 * The phone Chat settings sheet: smart run defaults.
 *
 * Model is one tap (the models this user ran most recently), Project is
 * recent-first rows with the full list behind "More…", a new chat starts as
 * "same as last chat" unless the project stores its own defaults, and the
 * settings that rarely change (Effort, Agent, Mode, Folder) fold into an
 * Advanced section with exactly the open-thread semantics they had in the
 * Chats drawer. Everything is derived from the user's own chat list.
 */

const NOW = Math.floor(Date.now() / 1000);

function project(id: string, extra: Partial<Project> = {}): Project {
  return {
    id, name: id, workdirs: [], repo: '', memory_namespace: '', status: 'active', north_star: '',
    last_seen_at: null, created_at: 0, updated_at: 0, ...extra,
  } as Project;
}

let projectList: Project[] = [];
let threads: Partial<HypervisorThread>[] = [];
let assistants: Record<string, unknown>[] = [];

const CLAUDE = {
  id: 'claude', label: 'Claude Code',
  models: ['default', 'opus', 'sonnet', 'haiku', 'claude-fable-5'],
  efforts: ['low', 'medium', 'high', 'xhigh', 'max'], effort: 'high', effortCap: 'xhigh',
};

function payloadFor(url: string): unknown {
  if (url.includes('/api/hypervisor/config')) {
    return { enabled: true, assistants, defaultAssistant: 'claude', workdir: '/home/dev' };
  }
  if (/\/api\/hypervisor\/threads\/?(\?|$)/.test(url)) {
    return {
      threads: threads.map((t) => ({
        assistant: 'claude', status: 'idle', created_at: NOW, updated_at: NOW, ...t,
      })),
    };
  }
  if (url.includes('/brief')) return null;
  if (url.includes('/api/projects')) return { projects: projectList };
  if (url.includes('/api/workspace/dirs')) {
    return { dirs: [{ path: '/home/dev', label: 'dev' }, { path: '/home/dev/umi', label: 'umi', is_git_repo: true }] };
  }
  return {};
}

const realFetch = globalThis.fetch;
const realMatchMedia = window.matchMedia;
const realMode = serverMode.value;

/** A phone: narrow and touch-first. */
function phone() {
  window.matchMedia = vi.fn((query: string) => ({
    matches: query.includes('max-width: 720px') || query.includes('pointer: coarse'),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
  phone();
  assistants = [CLAUDE];
  projectList = ['umi', 'kube-coder', 'sales', 'notes', 'docs'].map((id) => project(id));
  threads = [
    { id: 'a', title: 'older umi chat', model: 'default', project_id: 'umi', created_at: NOW - 9000, updated_at: NOW - 100 },
    { id: 'b', title: 'sales report', model: 'claude-fable-5', project_id: 'sales', created_at: NOW - 5000, updated_at: NOW - 4000 },
    { id: 'c', title: 'last started', model: 'opus', project_id: 'kube-coder', workdir: '/home/dev', created_at: NOW - 600, updated_at: NOW - 500 },
  ];
  localStorage.clear();
  _resetProjectsForTest();
  threadStore.value = [];
  config.value = null;
  selectedProject.value = '';
  selectedAssistant.value = '';
  selectedModel.value = '';
  selectedEffort.value = '';
  selectedWorkdir.value = '';
  newChatMode.value = '';
  activeStatus.value = '';
  serverMode.value = { ...realMode, readOnly: false, ctoEnabled: true };
  navigate('/hypervisor/');
  globalThis.fetch = vi.fn(async (url: string) => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => payloadFor(String(url)),
  })) as unknown as typeof fetch;
});

afterEach(() => {
  cleanup();
  window.matchMedia = realMatchMedia;
  globalThis.fetch = realFetch;
  localStorage.clear();
  closeThread();
  _resetProjectsForTest();
  serverMode.value = realMode;
  navigate('/hypervisor');
});

/** Render a NEW chat (bare /hypervisor after "New") and open ⚙. */
async function openNewChatSheet() {
  render(<HypervisorRoute />);
  // A bare entry reopens the newest chat; "New" then puts us in a new chat.
  await waitFor(() => expect(activeThreadId.value).not.toBeNull());
  navigate('/hypervisor');
  await waitFor(() => expect(activeThreadId.value).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: 'Chat settings' }));
  return screen.getByRole('dialog', { name: 'Chat settings' });
}

async function openThreadSheet(id: string) {
  navigate(`/hypervisor/${id}`);
  render(<HypervisorRoute />);
  await waitFor(() => expect(activeThreadId.value).toBe(id));
  await screen.findByTitle('last started');
  fireEvent.click(screen.getByRole('button', { name: 'Chat settings' }));
  return screen.getByRole('dialog', { name: 'Chat settings' });
}

describe('phone settings: model chips', () => {
  it('offers the 3 most recently used models as one-tap chips, current highlighted', async () => {
    const sheet = await openNewChatSheet();
    const group = within(sheet).getByRole('group', { name: 'Recent models' });
    const chips = within(group).getAllByRole('button');
    // Recency by last activity: umi chat (default) → kube-coder (opus) → sales (fable).
    expect(chips.map((c) => c.getAttribute('aria-label'))).toEqual(['default', 'opus', 'claude-fable-5']);
    await waitFor(() => expect(within(group).getByRole('button', { name: 'opus' }).getAttribute('aria-pressed')).toBe('true'));
    // The chip drops "claude-" so three fit; the name keeps the full id.
    expect(within(group).getByRole('button', { name: 'claude-fable-5' }).textContent).toBe('fable-5');
  });

  it('one tap on a chip switches the model', async () => {
    const sheet = await openNewChatSheet();
    fireEvent.click(within(sheet).getByRole('button', { name: 'claude-fable-5' }));
    expect(selectedModel.value).toBe('claude-fable-5');
  });

  it('"More models…" opens the full list in place, without a second tap', async () => {
    const sheet = await openNewChatSheet();
    fireEvent.click(within(sheet).getByRole('button', { name: /More models/ }));
    const list = within(sheet).getByRole('listbox', { name: 'Chat model' });
    expect(within(list).getAllByRole('option')).toHaveLength(5);
    // Five models: short enough that a touch screen gets no search box.
    expect(within(sheet).queryByLabelText('Search Chat model')).toBeNull();
    fireEvent.mouseDown(within(list).getByRole('option', { name: 'haiku' }));
    expect(selectedModel.value).toBe('haiku');
    // The list folds away and the pick is now a chip.
    expect(within(sheet).queryByRole('listbox', { name: 'Chat model' })).toBeNull();
    expect(within(sheet).getByRole('button', { name: 'haiku' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('disables the chips while a turn runs', async () => {
    const sheet = await openThreadSheet('c');
    act(() => {
      activeStatus.value = 'running';
    });
    for (const chip of within(within(sheet).getByRole('group', { name: 'Recent models' })).getAllByRole('button')) {
      expect((chip as HTMLButtonElement).disabled).toBe(true);
    }
  });
});

describe('phone settings: recent projects', () => {
  it('shows recent projects first as tap rows, with the rest behind More…', async () => {
    const sheet = await openNewChatSheet();
    const rows = within(within(sheet).getByRole('group', { name: 'Recent projects' })).getAllByRole('button');
    // 4 recent/topped-up rows + "More projects…".
    expect(rows.map((r) => r.querySelector('.hv-run-row-label')?.textContent)).toEqual([
      'umi', 'kube-coder', 'sales', 'notes', 'More projects…',
    ]);
    fireEvent.click(rows[2]);
    expect(selectedProject.value).toBe('sales');
    fireEvent.click(within(sheet).getByRole('button', { name: /More projects/ }));
    const list = within(sheet).getByRole('listbox', { name: 'Project for this chat' });
    expect(within(list).getByRole('option', { name: 'No project' })).toBeTruthy();
    expect(within(list).getByRole('option', { name: 'docs' })).toBeTruthy();
  });
});

describe('phone: a new chat starts as "same as last chat"', () => {
  it('prefills the project and model of the chat started most recently', async () => {
    const sheet = await openNewChatSheet();
    await waitFor(() => expect(selectedProject.value).toBe('kube-coder'));
    expect(selectedModel.value).toBe('opus');
    expect(within(sheet).getByText('same as last chat')).toBeTruthy();
  });

  it('lets a project’s saved defaults win over the last chat', async () => {
    projectList = projectList.map((p) =>
      p.id === 'kube-coder' ? { ...p, default_assistant: 'claude', default_model: 'sonnet', default_effort: 'max' } : p,
    );
    await openNewChatSheet();
    await waitFor(() => expect(selectedProject.value).toBe('kube-coder'));
    expect(selectedModel.value).toBe('sonnet');
    expect(selectedEffort.value).toBe('max');
  });

  it('a new chat’s folder follows its project’s folder', async () => {
    projectList = projectList.map((p) => (p.id === 'kube-coder' ? { ...p, workdirs: ['/home/dev/kube-coder'] } : p));
    const sheet = await openNewChatSheet();
    await waitFor(() => expect(selectedWorkdir.value).toBe('/home/dev/kube-coder'));
    // Switching to a project without a folder puts the default back.
    fireEvent.click(within(within(sheet).getByRole('group', { name: 'Recent projects' })).getAllByRole('button')[0]);
    await waitFor(() => expect(selectedWorkdir.value).toBe('/home/dev'));
  });
});

describe('phone settings: Advanced', () => {
  it('is collapsed by default and summarises the values it holds', async () => {
    const sheet = await openNewChatSheet();
    const toggle = within(sheet).getByRole('button', { name: /Advanced/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(within(sheet).queryByLabelText('Chat agent')).toBeNull();
    await waitFor(() => expect(toggle.textContent).toContain('high · Claude Code · ~ · Workspace'));
  });

  it('holds Effort, Agent, Mode and Folder, editable for a new chat', async () => {
    const sheet = await openNewChatSheet();
    fireEvent.click(within(sheet).getByRole('button', { name: /Advanced/ }));
    expect((within(sheet).getByLabelText('Reasoning effort') as HTMLSelectElement).disabled).toBe(false);
    expect((within(sheet).getByLabelText('Chat agent') as HTMLButtonElement).disabled).toBe(false);
    expect(within(sheet).getByLabelText('Mode for new chats')).toBeTruthy();
    expect((within(sheet).getByLabelText('Folder for new chats') as HTMLButtonElement).disabled).toBe(false);
    expect(within(sheet).queryByText(/fixed for this chat/)).toBeNull();
  });

  it('locks Agent, Mode and Folder for an open chat and says so', async () => {
    const sheet = await openThreadSheet('c');
    fireEvent.click(within(sheet).getByRole('button', { name: /Advanced/ }));
    expect((within(sheet).getByLabelText('Chat agent') as HTMLButtonElement).disabled).toBe(true);
    expect((within(sheet).getByLabelText("This chat's mode") as HTMLInputElement).disabled).toBe(true);
    const folder = within(sheet).getByLabelText("This chat's folder") as HTMLInputElement;
    expect(folder.disabled).toBe(true);
    expect(folder.value).toBe('~');
    expect(within(sheet).getByText(/fixed for this chat/)).toBeTruthy();
    expect(within(sheet).queryByLabelText('Folder for new chats')).toBeNull();
  });

  it('keeps the effort clamp hint, and disables Effort while a turn runs', async () => {
    threads = threads.map((t) => (t.id === 'c' ? { ...t, effort: 'max' } : t));
    const sheet = await openThreadSheet('c');
    fireEvent.click(within(sheet).getByRole('button', { name: /Advanced/ }));
    expect(within(sheet).getByLabelText('Runs xhigh')).toBeTruthy();
    act(() => {
      activeStatus.value = 'running';
    });
    expect((within(sheet).getByLabelText('Reasoning effort') as HTMLSelectElement).disabled).toBe(true);
  });

  it('hides Mode when the workspace does not offer CTO mode', async () => {
    serverMode.value = { ...realMode, readOnly: false, ctoEnabled: false };
    const sheet = await openNewChatSheet();
    const toggle = within(sheet).getByRole('button', { name: /Advanced/ });
    expect(toggle.textContent).not.toContain('Workspace');
    fireEvent.click(toggle);
    expect(within(sheet).queryByLabelText('Mode for new chats')).toBeNull();
  });
});

describe('phone: the Chats drawer no longer carries the run pickers', () => {
  it('has no Agent / Mode / Folder pickers', async () => {
    render(<HypervisorRoute />);
    await waitFor(() => expect(activeThreadId.value).not.toBeNull());
    navigate('/hypervisor');
    await waitFor(() => expect(activeThreadId.value).toBeNull());
    const drawer = document.querySelector('.hv-sidebar') as HTMLElement;
    expect(within(drawer).queryByLabelText('Chat agent')).toBeNull();
    expect(within(drawer).queryByLabelText('Mode for new chats')).toBeNull();
    expect(within(drawer).queryByLabelText('Folder for new chats')).toBeNull();
  });
});

describe('phone settings: agent warnings stay in plain view', () => {
  it('shows the missing-key alert and the free-model note without opening Advanced', async () => {
    assistants = [
      CLAUDE,
      { id: 'zen', label: 'Zen Free', models: [], ready: false, needs: 'ZEN_KEY', trainingDisclosure: true },
    ];
    const sheet = await openNewChatSheet();
    act(() => {
      selectedAssistant.value = 'zen';
    });
    expect(within(sheet).getByRole('alert').textContent).toContain('Zen Free needs an API key');
    expect(within(sheet).getByRole('note').textContent).toContain('Free models may use your prompts');
    expect(within(sheet).getByRole('button', { name: /Advanced/ }).getAttribute('aria-expanded')).toBe('false');
  });
});
