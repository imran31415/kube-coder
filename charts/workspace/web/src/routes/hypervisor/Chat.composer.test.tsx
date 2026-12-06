import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/preact';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';

let uploadImpl: (taskId: string, file: File) => Promise<string>;
vi.mock('../tasks/imageAttach', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../tasks/imageAttach')>()),
  uploadTaskFile: vi.fn((taskId: string, file: File) => uploadImpl(taskId, file)),
}));

import { Chat } from './Chat';
import {
  events,
  activeThreadId,
  activeStatus,
  selectedAssistant,
  threads,
  config,
  sending,
  chatError,
} from '../../store/hypervisor';
import { claudeReady } from '../../store/claude';
import { toasts } from '../../store/ui';
import { _resetEscapeStack } from '../../hooks/useEscape';
import { _resetInertCount } from '../../hooks/useFocusTrap';

/**
 * Composer attachment preview, duplicate guard and expand/collapse.
 *
 * happy-dom does no layout, so the textarea's scrollHeight is faked from its
 * line count, at the line height the hook derives from the computed style
 * (no CSS is loaded, so 1.5 × the default font size); that is enough to drive
 * the "3+ lines → offer the toggle" rule.
 */

function lineHeight(el: Element): number {
  return (parseFloat(getComputedStyle(el).fontSize) || 14) * 1.5;
}
let urlSeq = 0;

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, headers: { get: () => 'application/json' }, json: async () => ({}) })),
  );
  config.value = {
    enabled: true,
    defaultAssistant: 'claude',
    workdir: '/',
    readOnly: false,
    assistants: [{ id: 'claude', label: 'Claude Code', ready: true }] as never,
    commands: [{ name: 'review', kind: 'command', description: 'Review', argument_hint: '', scope: 'user' }],
  };
  activeThreadId.value = null;
  activeStatus.value = 'idle';
  sending.value = false;
  chatError.value = null;
  claudeReady.value = true;
  selectedAssistant.value = 'claude';
  threads.value = [];
  events.value = [];
  toasts.value = [];
  uploadImpl = async (_t, f) => `/home/dev/.claude-tasks/hypervisor/attachments/${f.name}`;
  URL.createObjectURL = vi.fn(() => `blob:preview-${++urlSeq}`);
  URL.revokeObjectURL = vi.fn();
  Object.defineProperty(HTMLTextAreaElement.prototype, 'scrollHeight', {
    configurable: true,
    get(this: HTMLTextAreaElement) {
      return this.value.split('\n').length * lineHeight(this);
    },
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (HTMLTextAreaElement.prototype as unknown as Record<string, unknown>).scrollHeight;
  _resetEscapeStack();
  _resetInertCount();
  events.value = [];
  threads.value = [];
  activeThreadId.value = null;
  selectedAssistant.value = '';
  config.value = null;
  toasts.value = [];
});

function composer() {
  return screen.getByPlaceholderText(/Message Kube-Coder/) as HTMLTextAreaElement;
}

function attach(container: Element, files: File[]) {
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  Object.defineProperty(input, 'files', { value: files, configurable: true });
  fireEvent.change(input);
}

const shot = (name: string, bytes = name) => new File([bytes], name, { type: 'image/png' });

function dialog() {
  return screen.queryByRole('dialog');
}

describe('Chat composer — attachment preview', () => {
  it('opens a thumbnail in a lightbox and returns focus to it on Esc', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('one.png'), shot('two.png', 'second')]);

    const thumb = screen.getByRole('button', { name: 'Preview one.png' });
    fireEvent.click(thumb);

    const d = await waitFor(() => {
      const el = dialog();
      expect(el).toBeTruthy();
      return el as HTMLElement;
    });
    expect(d.getAttribute('aria-modal')).toBe('true');
    expect(d.textContent).toContain('one.png');
    expect(d.textContent).toContain('1 of 2');
    expect((d.querySelector('img.lightbox-img') as HTMLImageElement).getAttribute('src')).toBe('blob:preview-1');

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(dialog()).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(thumb));
  });

  it('moves between images with the arrows and ←/→, wrapping at the ends', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('a.png'), shot('b.png', 'bb'), shot('c.png', 'ccc')]);
    fireEvent.click(screen.getByRole('button', { name: 'Preview a.png' }));
    await waitFor(() => expect(dialog()?.textContent).toContain('1 of 3'));

    fireEvent.click(screen.getByRole('button', { name: 'Next image' }));
    await waitFor(() => expect(dialog()?.textContent).toContain('b.png'));
    expect(dialog()?.textContent).toContain('2 of 3');

    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await waitFor(() => expect(dialog()?.textContent).toContain('3 of 3'));
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await waitFor(() => expect(dialog()?.textContent).toContain('1 of 3'));
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await waitFor(() => expect(dialog()?.textContent).toContain('c.png'));
  });

  it('Remove in the dialog drops the attachment, advances, and closes after the last', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('a.png'), shot('b.png', 'bb')]);
    fireEvent.click(screen.getByRole('button', { name: 'Preview a.png' }));
    await waitFor(() => expect(dialog()).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: /^Remove$/ }));
    await waitFor(() => expect(dialog()?.textContent).toContain('b.png'));
    expect(screen.queryByRole('button', { name: 'Preview a.png' })).toBeNull();
    expect(dialog()?.textContent).not.toContain('of'); // single image: no counter

    fireEvent.click(screen.getByRole('button', { name: /^Remove$/ }));
    await waitFor(() => expect(dialog()).toBeNull());
    expect(container.querySelectorAll('.hv-attachment')).toHaveLength(0);
    // The thumbnail that opened it is gone — focus lands back in the composer.
    await waitFor(() => expect(document.activeElement).toBe(composer()));
  });

  it('closes on the close button and on a backdrop click', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('a.png')]);
    fireEvent.click(screen.getByRole('button', { name: 'Preview a.png' }));
    await waitFor(() => expect(dialog()).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    await waitFor(() => expect(dialog()).toBeNull());

    fireEvent.click(screen.getByRole('button', { name: 'Preview a.png' }));
    await waitFor(() => expect(dialog()).toBeTruthy());
    fireEvent.click(document.querySelector('.modal-scrim')!);
    await waitFor(() => expect(dialog()).toBeNull());
  });

  it('the ✕ removes without opening the preview', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('a.png')]);
    fireEvent.click(screen.getByRole('button', { name: 'Remove a.png' }));
    await waitFor(() => expect(container.querySelectorAll('.hv-attachment')).toHaveLength(0));
    expect(dialog()).toBeNull();
  });
});

describe('Chat composer — duplicate guard', () => {
  it('skips a byte-identical re-attach and says so', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('image.png', 'same-bytes')]);
    expect(container.querySelectorAll('.hv-attachment')).toHaveLength(1);

    attach(container, [shot('image (1).png', 'same-bytes')]);
    await waitFor(() =>
      expect(toasts.value.map((t) => t.message)).toContain('Already attached: image (1).png'),
    );
    expect(container.querySelectorAll('.hv-attachment')).toHaveLength(1);
  });

  it('still attaches a different file of the same size', async () => {
    const { container } = render(<Chat />);
    attach(container, [shot('a.png', 'aaaa')]);
    attach(container, [shot('b.png', 'bbbb')]);
    await waitFor(() => expect(container.querySelectorAll('.hv-attachment')).toHaveLength(2));
    expect(toasts.value).toEqual([]);
  });
});

describe('Chat composer — expand / collapse', () => {
  const toggle = () => screen.queryByRole('button', { name: /(Expand|Collapse) composer/ });
  const form = (c: Element) => c.querySelector('form.hv-composer') as HTMLFormElement;

  it('offers the toggle only once the draft reaches three lines', async () => {
    render(<Chat />);
    fireEvent.input(composer(), { target: { value: 'one\ntwo' } });
    await new Promise((r) => requestAnimationFrame(r));
    expect(toggle()).toBeNull();

    fireEvent.input(composer(), { target: { value: 'one\ntwo\nthree' } });
    await waitFor(() => expect(toggle()).toBeTruthy());
    expect(toggle()!.getAttribute('aria-expanded')).toBe('false');
    expect(toggle()!.getAttribute('aria-label')).toBe('Expand composer');
    expect(toggle()!.getAttribute('title')).toMatch(/Shift/);
  });

  it('expands and collapses with the button, keeping the caret in the draft', async () => {
    const { container } = render(<Chat />);
    const ta = composer();
    fireEvent.input(ta, { target: { value: 'l1\nl2\nl3\nl4' } });
    ta.focus();
    ta.setSelectionRange(3, 5);
    await waitFor(() => expect(toggle()).toBeTruthy());

    fireEvent.click(toggle()!);
    await waitFor(() => expect(toggle()!.getAttribute('aria-expanded')).toBe('true'));
    expect(toggle()!.getAttribute('aria-label')).toBe('Collapse composer');
    expect(form(container).classList.contains('is-expanded')).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(ta));
    expect([ta.selectionStart, ta.selectionEnd]).toEqual([3, 5]);

    fireEvent.click(toggle()!);
    await waitFor(() => expect(toggle()!.getAttribute('aria-expanded')).toBe('false'));
  });

  it('Ctrl/Cmd+Shift+E toggles; Esc collapses', async () => {
    const { container } = render(<Chat />);
    const ta = composer();
    fireEvent.keyDown(ta, { key: 'E', ctrlKey: true, shiftKey: true });
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(true));
    // Expanded with a short draft still shows the toggle, so it can be undone.
    expect(toggle()!.getAttribute('aria-expanded')).toBe('true');

    fireEvent.keyDown(ta, { key: 'Escape' });
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(false));

    fireEvent.keyDown(ta, { key: 'e', metaKey: true, shiftKey: true });
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(true));
  });

  it('Esc closes the slash menu first and leaves the composer expanded', async () => {
    const { container } = render(<Chat />);
    const ta = composer();
    fireEvent.keyDown(ta, { key: 'E', ctrlKey: true, shiftKey: true });
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(true));

    fireEvent.input(ta, { target: { value: '/' } });
    await waitFor(() => expect(container.querySelector('.hv-slash-menu')).toBeTruthy());
    fireEvent.keyDown(ta, { key: 'Escape' });
    await waitFor(() => expect(container.querySelector('.hv-slash-menu')).toBeNull());
    expect(form(container).classList.contains('is-expanded')).toBe(true);
  });

  it('Enter still sends (Shift+Enter does not) while expanded, and a send collapses it', async () => {
    const { container } = render(<Chat />);
    const ta = composer();
    fireEvent.input(ta, { target: { value: 'a\nlong\nprompt' } });
    await waitFor(() => expect(toggle()).toBeTruthy());
    fireEvent.click(toggle()!);
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(true));

    fireEvent.keyDown(ta, { key: 'Enter', shiftKey: true });
    expect(events.value.filter((e) => e.role === 'user')).toHaveLength(0);

    fireEvent.keyDown(ta, { key: 'Enter' });
    await waitFor(() => expect(events.value.filter((e) => e.role === 'user')).toHaveLength(1));
    await waitFor(() => expect(form(container).classList.contains('is-expanded')).toBe(false));
    // The emptied draft is re-measured on the next frame and the toggle hides.
    await waitFor(() => expect(toggle()).toBeNull());
  });
});
