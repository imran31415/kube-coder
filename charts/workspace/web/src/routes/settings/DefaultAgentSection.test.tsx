import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Settings → Default agent (#958).

const api = vi.hoisted(() => ({
  get: vi.fn(),
  set: vi.fn(),
  list: vi.fn(),
}));
vi.mock('../../api/defaultAssistant', () => ({
  getDefaultAssistant: api.get,
  setDefaultAssistant: api.set,
}));
vi.mock('../../api/tasks', () => ({ listAssistants: api.list }));

import { DefaultAgentSection } from './DefaultAgentSection';
import { config, selectedAssistant } from '../../store/hypervisor';

const ASSISTANTS = [
  { id: 'claude', label: 'Claude Code', ready: true, default: true },
  { id: 'antigravity', label: 'Antigravity', ready: true },
  { id: 'deepseek', label: 'DeepSeek', ready: false, needs: 'DEEPSEEK_API_KEY' },
];

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockResolvedValue({ default_assistant: '', effective: 'claude', workspace_default: 'claude' });
  api.list.mockResolvedValue(ASSISTANTS);
});
afterEach(cleanup);

function select() {
  return screen.getByLabelText('Default agent') as HTMLSelectElement;
}

describe('DefaultAgentSection', () => {
  it('lists agents with a workspace-default option; not-ready agents are disabled', async () => {
    render(<DefaultAgentSection />);
    await screen.findByText('Default agent');
    const opts = Array.from(select().options).map((o) => [o.value, o.textContent, o.disabled]);
    expect(opts).toEqual([
      ['', 'Workspace default (Claude Code)', false],
      ['claude', 'Claude Code', false],
      ['antigravity', 'Antigravity', false],
      ['deepseek', 'DeepSeek · needs API key', true],
    ]);
    expect(select().value).toBe('');
  });

  it('POSTs the chosen agent and shows it as the effective default', async () => {
    api.set.mockResolvedValue({
      ok: true,
      default_assistant: 'antigravity',
      effective: 'antigravity',
      workspace_default: 'claude',
    });
    render(<DefaultAgentSection />);
    await screen.findByText('Default agent');
    fireEvent.change(select(), { target: { value: 'antigravity' } });
    await waitFor(() => expect(api.set).toHaveBeenCalledWith('antigravity'));
    await waitFor(() => expect(select().value).toBe('antigravity'));
    expect(document.querySelector('.settings-row-label')!.textContent).toContain('Antigravity');
  });

  it('clears back to the workspace default with an empty value', async () => {
    api.get.mockResolvedValue({ default_assistant: 'antigravity', effective: 'antigravity', workspace_default: 'claude' });
    api.set.mockResolvedValue({ ok: true, default_assistant: '', effective: 'claude', workspace_default: 'claude' });
    render(<DefaultAgentSection />);
    await screen.findByText('Default agent');
    expect(select().value).toBe('antigravity');
    fireEvent.change(select(), { target: { value: '' } });
    await waitFor(() => expect(api.set).toHaveBeenCalledWith(''));
    await waitFor(() => expect(select().value).toBe(''));
  });

  it('keeps the old choice when the server refuses', async () => {
    api.set.mockRejectedValue(new Error('Antigravity is not ready'));
    render(<DefaultAgentSection />);
    await screen.findByText('Default agent');
    fireEvent.change(select(), { target: { value: 'antigravity' } });
    await waitFor(() => expect(api.set).toHaveBeenCalled());
    await waitFor(() => expect(select().disabled).toBe(false));
    expect(select().value).toBe('');
  });

  it('syncs the live Hypervisor store immediately on save (#994)', async () => {
    config.value = {
      enabled: true,
      defaultAssistant: 'claude',
      workdir: '/home/dev',
      readOnly: false,
      assistants: [],
    };
    selectedAssistant.value = 'claude';
    api.set.mockResolvedValue({
      ok: true,
      default_assistant: 'antigravity',
      effective: 'antigravity',
      workspace_default: 'claude',
    });
    render(<DefaultAgentSection />);
    await screen.findByText('Default agent');
    fireEvent.change(select(), { target: { value: 'antigravity' } });
    await waitFor(() => expect(config.value?.defaultAssistant).toBe('antigravity'));
    expect(selectedAssistant.value).toBe('antigravity');
  });

  it('renders nothing when the endpoint is unavailable', async () => {
    api.get.mockRejectedValue(new Error('404'));
    const { container } = render(<DefaultAgentSection />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });
});
