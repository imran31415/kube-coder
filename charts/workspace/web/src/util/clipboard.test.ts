import { afterEach, describe, expect, it, vi } from 'vitest';
import { writeClipboard } from './clipboard';

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, 'clipboard', { value, configurable: true });
}

/** Stub document.execCommand; records the text that was selected at 'copy'. */
function stubExecCommand(result: boolean | 'throw') {
  const copied: string[] = [];
  const exec = vi.fn((cmd: string) => {
    if (result === 'throw') throw new Error('SecurityError');
    if (cmd === 'copy') copied.push((document.activeElement as HTMLTextAreaElement)?.value ?? '');
    return result;
  });
  Object.defineProperty(document, 'execCommand', { value: exec, configurable: true });
  return { copied, exec };
}

describe('writeClipboard', () => {
  afterEach(() => {
    setClipboard(undefined);
    Object.defineProperty(document, 'execCommand', { value: undefined, configurable: true });
  });

  it('uses the Clipboard API when it is there', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    const { exec } = stubExecCommand(true);
    await writeClipboard('hello');
    expect(writeText).toHaveBeenCalledWith('hello');
    expect(exec).not.toHaveBeenCalled();
  });

  it('falls back to execCommand on an insecure page with no Clipboard API', async () => {
    setClipboard(undefined);
    const { copied } = stubExecCommand(true);
    await writeClipboard('ssh-ed25519 AAAA');
    expect(copied).toEqual(['ssh-ed25519 AAAA']);
  });

  it('falls back to execCommand when the Clipboard API refuses', async () => {
    setClipboard({ writeText: vi.fn().mockRejectedValue(new Error('NotAllowedError')) });
    const { copied } = stubExecCommand(true);
    await writeClipboard('x');
    expect(copied).toEqual(['x']);
  });

  it('cleans up the helper textarea and restores focus', async () => {
    setClipboard(undefined);
    stubExecCommand(true);
    const btn = document.createElement('button');
    document.body.appendChild(btn);
    btn.focus();
    await writeClipboard('x');
    expect(document.querySelector('textarea')).toBeNull();
    expect(document.activeElement).toBe(btn);
    btn.remove();
  });

  it.each([false, 'throw' as const])('rejects when no path copied (execCommand → %s)', async (r) => {
    setClipboard(undefined);
    stubExecCommand(r);
    await expect(writeClipboard('x')).rejects.toThrow();
  });

  it('copies synchronously inside the click on an insecure page, even if a Clipboard API is present', () => {
    // On plain http writeText can only be refused, and awaiting that refusal
    // can outlive the click's user activation (WebKit allows ~1s), so the
    // selection copy must run before writeClipboard first yields.
    const writeText = vi.fn().mockRejectedValue(new Error('NotAllowedError'));
    setClipboard({ writeText });
    Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true });
    try {
      const { copied } = stubExecCommand(true);
      const p = writeClipboard('sync');
      expect(copied).toEqual(['sync']); // before any await
      expect(writeText).not.toHaveBeenCalled();
      return p;
    } finally {
      delete (window as { isSecureContext?: boolean }).isSecureContext;
    }
  });

  it('keeps iOS from zooming or scrolling to the helper textarea', async () => {
    setClipboard(undefined);
    let fontSize = '';
    const focusOpts: unknown[] = [];
    const orig = HTMLElement.prototype.focus;
    HTMLElement.prototype.focus = function (this: HTMLElement, o?: FocusOptions) {
      if (this instanceof HTMLTextAreaElement) {
        fontSize = this.style.fontSize;
        focusOpts.push(o);
      }
      return orig.call(this, o);
    };
    try {
      stubExecCommand(true);
      await writeClipboard('x');
    } finally {
      HTMLElement.prototype.focus = orig;
    }
    // iOS Safari zooms the page when a field under 16px takes focus.
    expect(fontSize).toBe('16px');
    expect(focusOpts).toEqual([{ preventScroll: true }]);
  });

  it("puts back the user's text selection after a selection copy", async () => {
    setClipboard(undefined);
    const p = document.createElement('p');
    p.textContent = 'some selected words';
    document.body.appendChild(p);
    const range = document.createRange();
    range.setStart(p.firstChild!, 5);
    range.setEnd(p.firstChild!, 13);
    const sel = document.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);
    // A real browser moves the document selection into the helper textarea
    // when it is selected (checked in Chromium, Firefox and WebKit); happy-dom
    // doesn't, so mimic it where the copy happens.
    Object.defineProperty(document, 'execCommand', {
      value: () => {
        document.getSelection()!.removeAllRanges();
        return true;
      },
      configurable: true,
    });
    await writeClipboard('x');
    expect(document.getSelection()!.toString()).toBe('selected');
    p.remove();
  });

  it('rejects when execCommand does not exist at all', async () => {
    setClipboard(undefined);
    await expect(writeClipboard('x')).rejects.toThrow();
  });
});
