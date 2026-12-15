import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  list: vi.fn(),
  install: vi.fn(),
  refreshHv: vi.fn(),
}));

vi.mock('../../api/harnesses', () => ({
  listHarnesses: api.list,
  installHarness: api.install,
}));
vi.mock('../../store/hypervisor', () => ({
  refreshHypervisorConfig: api.refreshHv,
}));

import { HarnessesSection } from './HarnessesSection';

const SAMPLE = [
  {
    id: 'claude',
    title: 'Claude Code',
    assistants: ['claude'],
    bins: ['claude'],
    pinned_version: '2.1.347',
    installed_version: '2.1.347',
    image_provided: true,
    state: 'installed' as const,
    installing: false,
    log: '',
    error: null,
  },
  {
    id: 'codex',
    title: 'Codex',
    assistants: ['codex'],
    bins: ['codex'],
    pinned_version: '0.177.4',
    installed_version: null,
    image_provided: false,
    state: 'available' as const,
    installing: false,
    log: '',
    error: null,
  },
  {
    id: 'dsh',
    title: 'DeepSeek Harness',
    assistants: ['deepseek-harness'],
    bins: ['dsh'],
    pinned_version: '0.3.0-rc.2',
    installed_version: '0.2.1-rc.5',
    image_provided: false,
    state: 'outdated' as const,
    installing: false,
    log: '',
    error: null,
  },
];

describe('HarnessesSection (#1039)', () => {
  beforeEach(() => {
    api.list.mockReset();
    api.install.mockReset();
    api.refreshHv.mockReset();
  });

  it('renders installed, available, and outdated harnesses with clear actions', async () => {
    api.list.mockResolvedValue(SAMPLE);
    render(<HarnessesSection />);

    await waitFor(() => expect(screen.getByText('Agent harnesses')).toBeInTheDocument());
    expect(screen.getByText('Claude Code')).toBeInTheDocument();
    expect(screen.getByText('Codex')).toBeInTheDocument();
    expect(screen.getByText('DeepSeek Harness')).toBeInTheDocument();
    expect(screen.getByText('0.2.1-rc.5 → 0.3.0-rc.2')).toBeInTheDocument();

    expect(screen.getByRole('button', { name: 'Installed Claude Code' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Install Codex' })).not.toBeDisabled();
    expect(screen.getByRole('button', { name: 'Update DeepSeek Harness' })).not.toBeDisabled();
  });

  it('triggers on-demand install and flips the row to Installing…', async () => {
    api.list.mockResolvedValue(SAMPLE);
    api.install.mockResolvedValue({
      ok: true,
      harness: { ...SAMPLE[1], state: 'installing', installing: true, log: 'Starting install of codex…' },
    });

    render(<HarnessesSection />);
    const btn = await screen.findByRole('button', { name: 'Install Codex' });
    fireEvent.click(btn);

    await waitFor(() => expect(api.install).toHaveBeenCalledWith('codex'));
    expect(await screen.findByRole('button', { name: 'Installing… Codex' })).toBeDisabled();
  });

  it('stays hidden when the endpoint is unavailable (older workspace server)', async () => {
    api.list.mockRejectedValue(new Error('404'));
    const { container } = render(<HarnessesSection />);
    await waitFor(() => expect(api.list).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });
});
