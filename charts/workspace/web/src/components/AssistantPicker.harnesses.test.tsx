import { fireEvent, render, screen } from '@testing-library/preact';
import { describe, expect, it, vi } from 'vitest';
import { AssistantPicker, HARNESS_PREFIX } from './AssistantPicker';
import type { HypervisorAssistant } from '../api/hypervisor';
import type { HarnessStatus } from '../api/harnesses';

const CLAUDE: HypervisorAssistant = {
  id: 'claude',
  label: 'Claude Code',
  ready: true,
  models: ['default', 'opus'],
  efforts: ['low', 'high'],
  effort: 'high',
};

const HARNESSES: HarnessStatus[] = [
  {
    id: 'claude',
    title: 'Claude Code',
    assistants: ['claude'],
    bins: ['claude'],
    pinned_version: '2.1.347',
    installed_version: '2.1.347',
    image_provided: true,
    state: 'installed',
  },
  {
    id: 'codex',
    title: 'Codex',
    assistants: ['codex'],
    bins: ['codex'],
    pinned_version: '0.177.4',
    installed_version: null,
    image_provided: false,
    state: 'available',
  },
];

describe('AssistantPicker — installable harnesses (#1039)', () => {
  it('lists uninstalled harnesses under "Available to install" and offers inline install', () => {
    const onInstall = vi.fn();
    render(
      <AssistantPicker
        assistants={[CLAUDE]}
        assistant={`${HARNESS_PREFIX}codex`}
        model=""
        effort=""
        onAssistant={vi.fn()}
        onModel={vi.fn()}
        onEffort={vi.fn()}
        harnesses={HARNESSES}
        onInstallHarness={onInstall}
      />,
    );

    const select = screen.getByLabelText('Assistant') as HTMLSelectElement;
    const optgroup = select.querySelector('optgroup');
    expect(optgroup?.getAttribute('label')).toBe('Available to install');
    expect(select.textContent).toContain('Codex · install on demand');

    const installBtn = screen.getByRole('button', { name: 'Install Codex' });
    fireEvent.click(installBtn);
    expect(onInstall).toHaveBeenCalledWith('codex');
  });
});
