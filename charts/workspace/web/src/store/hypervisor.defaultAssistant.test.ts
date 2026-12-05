import { describe, expect, it, beforeEach, vi } from 'vitest';
import type { HypervisorConfig } from '../api/hypervisor';

// A default agent changed in Settings (#958) reaches the new-chat picker on the
// next config load, unless the user had picked another agent by hand.

const { getHypervisorConfig } = vi.hoisted(() => ({ getHypervisorConfig: vi.fn() }));

vi.mock('../api/hypervisor', () => ({
  getHypervisorConfig: (...a: unknown[]) => getHypervisorConfig(...a),
  listThreads: vi.fn(() => Promise.resolve([])),
  renameThread: vi.fn(),
  setThreadModel: vi.fn(),
  setThreadEffort: vi.fn(),
  createThread: vi.fn(),
  getThread: vi.fn(),
  sendThreadMessage: vi.fn(),
  stopThread: vi.fn(),
  deleteThread: vi.fn(),
}));
vi.mock('../api/tasks', () => ({ listTasks: vi.fn() }));
vi.mock('./router', () => ({
  navigate: vi.fn(),
  currentPath: { value: '/hypervisor' },
}));

import {
  config,
  initHypervisor,
  selectedAssistant,
  selectedModel,
  selectedEffort,
} from './hypervisor';

function cfg(defaultAssistant: string): HypervisorConfig {
  return {
    enabled: true,
    defaultAssistant,
    workdir: '/home/dev',
    readOnly: false,
    assistants: [
      { id: 'claude', label: 'Claude Code', models: ['opus', 'sonnet'], efforts: ['low', 'high'], effort: 'high' },
      {
        id: 'antigravity',
        label: 'Antigravity',
        models: ['gemini-4-neon', 'gemini-3.8-flash'],
        efforts: ['low', 'medium', 'high'],
        effort: 'medium',
      },
      { id: 'codex', label: 'Codex' },
    ],
  };
}

describe('initHypervisor follows a changed default agent (#958)', () => {
  beforeEach(() => {
    config.value = null;
    selectedAssistant.value = '';
    selectedModel.value = '';
    selectedEffort.value = '';
  });

  it('re-seeds assistant, model and effort when the picker sat on the old default', async () => {
    getHypervisorConfig.mockResolvedValue(cfg('claude'));
    await initHypervisor();
    expect(selectedAssistant.value).toBe('claude');
    expect(selectedModel.value).toBe('opus');

    getHypervisorConfig.mockResolvedValue(cfg('antigravity'));
    await initHypervisor();
    expect(selectedAssistant.value).toBe('antigravity');
    expect(selectedModel.value).toBe('gemini-4-neon');
    expect(selectedEffort.value).toBe('medium');
  });

  it('leaves a hand-picked agent alone', async () => {
    getHypervisorConfig.mockResolvedValue(cfg('claude'));
    await initHypervisor();
    selectedAssistant.value = 'codex';

    getHypervisorConfig.mockResolvedValue(cfg('antigravity'));
    await initHypervisor();
    expect(selectedAssistant.value).toBe('codex');
  });
});
