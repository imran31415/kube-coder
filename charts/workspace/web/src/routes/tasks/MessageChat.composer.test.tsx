import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  getTask: vi.fn(),
  sendFollowup: vi.fn(),
  pushToast: vi.fn(),
  upload: vi.fn(),
}));

vi.mock('../../api/tasks', () => ({ sendTaskKey: vi.fn(), getTask: mocks.getTask }));
vi.mock('../../store/tasks', () => ({ sendFollowup: mocks.sendFollowup }));
// Icon reads the skin from this store; the Slate skin keeps these tests on the stroke icons.
vi.mock('../../store/ui', () => ({ pushToast: mocks.pushToast, skin: { value: 'default' } }));
vi.mock('./TerminalPane', () => ({ TerminalPane: () => <div title="Task terminal" /> }));
// The real attach module (paste parsing, duplicate guard) with only the
// network upload stubbed.
vi.mock('./imageAttach', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./imageAttach')>()),
  uploadTaskImage: mocks.upload,
}));

import { MessageChat } from './MessageChat';
import { serverMode } from '../../store/server-mode';
import { _resetEscapeStack } from '../../hooks/useEscape';
import { _resetInertCount } from '../../hooks/useFocusTrap';

/** The Builds "Send message" composer shares the Hypervisor chat's preview,
 *  duplicate guard and expand toggle (one hook/component, two call sites). */

let seq = 0;
let taskId = '';

beforeEach(() => {
  taskId = `task-composer-${++seq}`;
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  mocks.getTask.mockResolvedValue({ task_id: taskId, status: 'running' });
  mocks.sendFollowup.mockResolvedValue(undefined);
  mocks.pushToast.mockReset();
  mocks.upload.mockImplementation(async (_id: string, f: File) => `/home/dev/.claude-tasks/x/${f.name}`);
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:mc-${++n}`);
  URL.revokeObjectURL = vi.fn();
  Object.defineProperty(HTMLTextAreaElement.prototype, 'scrollHeight', {
    configurable: true,
    get(this: HTMLTextAreaElement) {
      return this.value.split('\n').length * (parseFloat(getComputedStyle(this).fontSize) || 14) * 1.5;
    },
  });
});

afterEach(() => {
  cleanup();
  delete (HTMLTextAreaElement.prototype as unknown as Record<string, unknown>).scrollHeight;
  _resetEscapeStack();
  _resetInertCount();
});

function pick(container: Element, files: File[]) {
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  Object.defineProperty(input, 'files', { value: files, configurable: true });
  fireEvent.change(input);
}
const png = (name: string, bytes = name) => new File([bytes], name, { type: 'image/png' });
const input = () => screen.getByRole('textbox', { name: 'Reply to the assistant' }) as HTMLTextAreaElement;

describe('MessageChat composer', () => {
  it('previews an attached image and removes it from the dialog', async () => {
    const { container } = render(<MessageChat taskId={taskId} status="running" />);
    pick(container, [png('shot.png')]);
    fireEvent.click(await screen.findByRole('button', { name: 'Preview shot.png' }));
    const d = await screen.findByRole('dialog');
    expect(d.textContent).toContain('shot.png');

    fireEvent.click(screen.getByRole('button', { name: /^Remove$/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(container.querySelectorAll('.mc-chip')).toHaveLength(0);
  });

  it('skips a byte-identical re-paste with an "Already attached" notice', async () => {
    const { container } = render(<MessageChat taskId={taskId} status="running" />);
    pick(container, [png('pasted.png', 'bytes')]);
    pick(container, [png('pasted-again.png', 'bytes')]);
    await waitFor(() =>
      expect(mocks.pushToast).toHaveBeenCalledWith('Already attached: pasted-again.png', expect.anything()),
    );
    expect(container.querySelectorAll('.mc-chip')).toHaveLength(1);
  });

  it('offers the expand toggle for a long reply and collapses after sending', async () => {
    const { container } = render(<MessageChat taskId={taskId} status="running" />);
    expect(screen.queryByRole('button', { name: 'Expand composer' })).toBeNull();
    fireEvent.input(input(), { target: { value: 'a\nb\nc' } });
    const btn = await screen.findByRole('button', { name: 'Expand composer' });
    fireEvent.click(btn);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Collapse composer' }).getAttribute('aria-expanded')).toBe('true'),
    );

    // This composer keeps its own send key: Cmd/Ctrl+Enter.
    fireEvent.keyDown(input(), { key: 'Enter', ctrlKey: true });
    await waitFor(() => expect(mocks.sendFollowup).toHaveBeenCalledWith(taskId, 'a\nb\nc'));
    await waitFor(() => expect(screen.queryByRole('button', { name: /composer/ })).toBeNull());
    expect(container.querySelector('textarea')!.value).toBe('');
  });
});
