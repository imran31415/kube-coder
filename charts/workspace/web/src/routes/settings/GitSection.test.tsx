import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { afterEach, describe, expect, it, beforeEach, vi } from 'vitest';
import type { GithubFullStatus, GitAuthMode } from '../../api/github';

let status: () => Promise<GithubFullStatus>;
const modeCalls: GitAuthMode[] = [];
vi.mock('../../api/github', async (orig) => ({
  ...(await orig<typeof import('../../api/github')>()),
  getGithubFullStatus: () => status(),
  setAuthMode: (m: GitAuthMode) => {
    modeCalls.push(m);
    return Promise.resolve({ auth_mode: m, app_available: true } as GithubFullStatus);
  },
}));

import { GitSection } from './GitSection';
import { toasts } from '../../store/ui';

describe('GitSection auth mode', () => {
  beforeEach(() => {
    modeCalls.length = 0;
  });

  it('switches to the App-managed mode on click', async () => {
    status = () =>
      Promise.resolve({
        auth_mode: 'personal',
        app_available: true,
        gh_cli: { authenticated: true, username: 'imran31415' },
        git_config: { user_name: 'Imran', user_email: 'i@example.com' },
      });
    render(<GitSection />);
    const appBtn = (await screen.findByText('App (managed)')) as HTMLButtonElement;
    // Personal is active initially, so App is clickable.
    expect(appBtn.disabled).toBe(false);
    fireEvent.click(appBtn);
    await waitFor(() => expect(modeCalls).toEqual(['app']));
  });

  it('disables the App option when the App flow is not configured', async () => {
    status = () =>
      Promise.resolve({ auth_mode: 'personal', app_available: false });
    render(<GitSection />);
    const appBtn = (await screen.findByText('App (managed)')) as HTMLButtonElement;
    expect(appBtn.disabled).toBe(true);
    fireEvent.click(appBtn);
    // Disabled → no switch attempted.
    expect(modeCalls).toEqual([]);
  });
});

describe('GitSection SSH key copy', () => {
  const KEY = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest dev@workspace';

  beforeEach(() => {
    toasts.value = [];
    status = () =>
      Promise.resolve({ auth_mode: 'app', app_available: true, ssh: { configured: true, public_key: KEY } });
  });

  afterEach(() => {
    // Leave no stubbed clipboard or execCommand behind for later tests.
    delete (navigator as { clipboard?: unknown }).clipboard;
    delete (document as { execCommand?: unknown }).execCommand;
  });

  function setClipboard(value: unknown) {
    Object.defineProperty(navigator, 'clipboard', { value, configurable: true });
  }

  function stubExecCommand(result: boolean) {
    const copied: string[] = [];
    const exec = vi.fn((cmd: string) => {
      if (cmd === 'copy') copied.push((document.activeElement as HTMLTextAreaElement)?.value ?? '');
      return result;
    });
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true });
    return copied;
  }

  it('copies the key with the Clipboard API', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    render(<GitSection />);
    fireEvent.click(await screen.findByText('Copy'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(KEY));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toEqual(['SSH public key copied']));
  });

  it('falls back to a selection copy when the Clipboard API is unavailable (plain http)', async () => {
    setClipboard(undefined);
    const copied = stubExecCommand(true);
    render(<GitSection />);
    fireEvent.click(await screen.findByText('Copy'));
    await waitFor(() => expect(copied).toEqual([KEY]));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toEqual(['SSH public key copied']));
  });

  it('falls back when the Clipboard API refuses the write', async () => {
    setClipboard({ writeText: vi.fn().mockRejectedValue(new Error('NotAllowedError')) });
    const copied = stubExecCommand(true);
    render(<GitSection />);
    fireEvent.click(await screen.findByText('Copy'));
    await waitFor(() => expect(copied).toEqual([KEY]));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toEqual(['SSH public key copied']));
  });

  it('says so instead of claiming success when every copy path fails', async () => {
    setClipboard(undefined);
    stubExecCommand(false);
    render(<GitSection />);
    fireEvent.click(await screen.findByText('Copy'));
    await waitFor(() =>
      expect(toasts.value.map((t) => t.message)).toEqual([
        "Couldn't copy the SSH public key — select it and copy it by hand",
      ]),
    );
  });
});
