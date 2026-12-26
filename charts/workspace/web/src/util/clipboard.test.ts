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

  it('rejects when execCommand does not exist at all', async () => {
    setClipboard(undefined);
    await expect(writeClipboard('x')).rejects.toThrow();
  });
});
