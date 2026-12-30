import { act, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  uploadBatch: vi.fn(),
  uploadZip: vi.fn(),
  listFiles: vi.fn(),
  statFile: vi.fn(),
  previewFile: vi.fn(),
  makeDirectory: vi.fn(),
  findFiles: vi.fn(),
}));

vi.mock('../../api/files', async (orig) => ({
  ...(await orig<typeof import('../../api/files')>()),
  listFiles: mocks.listFiles,
  statFile: mocks.statFile,
  previewFile: mocks.previewFile,
  makeDirectory: mocks.makeDirectory,
  findFiles: mocks.findFiles,
  uploadBatch: mocks.uploadBatch,
  uploadZip: mocks.uploadZip,
}));
vi.mock('../../store/metrics', async (orig) => ({
  ...(await orig<typeof import('../../store/metrics')>()),
  refreshMetrics: vi.fn(),
}));

import * as FilesRoute from './index';
import { ApiError } from '../../api/client';
import { metrics } from '../../store/metrics';
import { toasts } from '../../store/ui';
import { serverMode } from '../../store/server-mode';
import { currentPath, currentSearch, navigate } from '../../store/router';
import type { SystemMetrics } from '../../api/metrics';
import type { FileEntry, FileStat } from '../../api/files';
import { SLOW_AFTER_MS, describeFilesError } from './useFilesLocation';
import { useFileFind } from './useFileFind';

const Files = FilesRoute.FilesRoute;
const MSG = 'Upload storage is full: raise files.uploadQuota in the chart values.';

const entry = (name: string, kind: FileEntry['kind'] = 'file'): FileEntry =>
  ({ name, kind, size: 5, mtime: 1_700_000_000 });

/** Open the page at a URL query, as a deep link or a reload would. */
function at(search: string) {
  window.history.replaceState({}, '', `/files${search}`);
  currentSearch.value = search;
}

beforeEach(() => {
  mocks.listFiles.mockReset().mockResolvedValue({ path: '', entries: [] });
  mocks.statFile.mockReset();
  mocks.previewFile.mockReset().mockResolvedValue(
    { kind: 'text', path: '', mime: 'text/plain', size: 5, content: 'hello', truncated: false });
  mocks.makeDirectory.mockReset().mockResolvedValue(undefined);
  metrics.value = null;
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  at('');
  currentPath.value = '/files';
});

function setUsage(used: number, quota: number) {
  metrics.value = {
    uploads: { used_bytes: used, quota_bytes: quota, available_bytes: quota - used,
               percent: quota ? (used / quota) * 100 : 0 },
  } as unknown as SystemMetrics;
}

function pick(container: Element, selector: string, file: File) {
  const input = container.querySelector(selector) as HTMLInputElement;
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  fireEvent.change(input);
}

describe('Files upload storage (#556)', () => {
  beforeEach(() => {
    toasts.value = [];
    metrics.value = null;
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
    mocks.uploadBatch.mockReset();
    mocks.uploadZip.mockReset();
  });

  it('shows how full upload storage is', async () => {
    setUsage(1024 * 1024 * 1024, 2 * 1024 * 1024 * 1024);
    render(<Files />);
    await waitFor(() => expect(screen.getByText(/Upload storage: 1\.0 GB of 2\.0 GB used \(50%\)/)).toBeTruthy());
  });

  it('turns the note into an alert near the limit', async () => {
    setUsage(95, 100);
    render(<Files />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Upload storage'));
  });

  it('says nothing when no limit is set or the pod is older', async () => {
    setUsage(5, 0);
    const { container, rerender } = render(<Files />);
    await waitFor(() => expect(container.querySelector('.files-table')).not.toBeNull());
    expect(container.textContent).not.toContain('Upload storage');
    metrics.value = {} as SystemMetrics;
    rerender(<Files />);
    expect(container.textContent).not.toContain('Upload storage');
  });

  it("puts the server's reason in the batch failure toast", async () => {
    mocks.uploadBatch.mockResolvedValue({ done: 0, failed: [{ name: 'a.bin', error: MSG }] });
    const { container } = render(<Files />);
    pick(container, 'input[type=file][multiple]:not([accept])', new File(['x'], 'a.bin'));
    await waitFor(() => expect(toasts.value.length).toBeGreaterThan(0));
    expect(toasts.value[0].kind).toBe('danger');
    expect(toasts.value[0].message).toContain('a.bin');
    expect(toasts.value[0].message).toContain('files.uploadQuota');
  });

  it("shows the server's reason when an unzip is refused", async () => {
    mocks.uploadZip.mockRejectedValue(new ApiError(MSG, 507, { code: 'upload_quota_exceeded' }));
    const { container } = render(<Files />);
    pick(container, 'input[accept=".zip"]', new File(['x'], 'a.zip'));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toContain(MSG));
  });
});

describe('Files deep links (#940)', () => {
  it('opens the folder a link names', async () => {
    mocks.statFile.mockResolvedValue({ path: 'sub', kind: 'dir', dir: 'sub' });
    mocks.listFiles.mockResolvedValue({ path: 'sub', entries: [entry('nested.txt')] });
    at('?path=sub');
    const { container } = render(<Files />);
    await screen.findByText('nested.txt');
    expect(mocks.listFiles).toHaveBeenCalledWith('sub');
    expect(container.querySelector('.files-crumbs')?.textContent).toBe('/home/dev/sub');
  });

  it('opens a linked file in its folder, selected and previewed, and re-lists nothing to switch files', async () => {
    mocks.statFile.mockImplementation((p: string) => Promise.resolve({ path: p, kind: 'file', dir: 'sub' }));
    mocks.listFiles.mockResolvedValue({ path: 'sub', entries: [entry('nested.txt'), entry('other.txt')] });
    at('?path=sub/nested.txt');
    const { container } = render(<Files />);
    await waitFor(() => expect(container.querySelector('.files-row-selected')?.textContent).toContain('nested.txt'));
    // The preview loads in an effect after the row renders.
    await waitFor(() => expect(mocks.previewFile).toHaveBeenCalledWith('sub/nested.txt'));
    await screen.findByText('hello');

    fireEvent.click(screen.getByText('other.txt'));
    await waitFor(() => expect(mocks.previewFile).toHaveBeenLastCalledWith('sub/other.txt'));
    expect(currentSearch.value).toBe('?path=sub/other.txt');
    expect(mocks.listFiles).toHaveBeenCalledTimes(1);
  });

  it('writes the folder into the URL when you open it', async () => {
    mocks.listFiles.mockResolvedValue({ path: '', entries: [entry('sub', 'dir')] });
    render(<Files />);
    fireEvent.click(await screen.findByText('sub/'));
    expect(currentPath.value).toBe('/files');
    expect(currentSearch.value).toBe('?path=sub');
  });

  it('offers to create missing folders, then says the file is still to add', async () => {
    const target = '.credentials/dubsado-session.json';
    mocks.statFile
      .mockResolvedValueOnce({ path: target, kind: 'missing', dir: '' })
      .mockResolvedValueOnce({ path: target, kind: 'missing', dir: '.credentials' });
    mocks.listFiles.mockImplementation((p: string) => Promise.resolve({ path: p, entries: [], hidden_count: 0 }));
    at(`?path=${target}`);
    render(<Files />);

    const create = await screen.findByRole('button', { name: 'Create folder .credentials' });
    expect(screen.getByText(/doesn't exist yet/).textContent).toContain('dubsado-session.json');
    fireEvent.click(create);
    await waitFor(() => expect(mocks.makeDirectory).toHaveBeenCalledWith('.credentials'));

    await screen.findByText(/Use Upload to add it here/);
    expect(mocks.listFiles).toHaveBeenLastCalledWith('.credentials');
    expect(screen.getByText(/Hidden folder/)).toBeTruthy();
  });

  it('says how many hidden items the folder has and how to open one', async () => {
    mocks.listFiles.mockResolvedValue({ path: '', entries: [entry('a.txt')], hidden_count: 4 });
    render(<Files />);
    await screen.findByText(/4 hidden items/);
    expect(screen.getByText('Open one by path').getAttribute('for')).toBe('files-filter');
  });

  it('explains an unavailable location and offers a way home', async () => {
    mocks.statFile.mockRejectedValue(new ApiError('not a file', 404, { error: 'not a file' }));
    at('?path=.claude-tasks');
    render(<Files />);
    expect((await screen.findByRole('alert')).textContent).toContain("This location isn't available.");
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Go to /home/dev' }));
    expect(currentPath.value).toBe('/files');
    expect(currentSearch.value).toBe('');
  });

  it('shows the server reference on a failure and retries on demand', async () => {
    mocks.listFiles.mockRejectedValueOnce(
      new ApiError('The request could not be completed. Try again.', 500,
        { code: 'internal_error', error_id: 'abc123def456' }));
    render(<Files />);
    expect((await screen.findByRole('alert')).textContent).toContain("Couldn't read this folder (ref abc123def456).");
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(mocks.listFiles).toHaveBeenCalledTimes(2);
  });

  it('refuses a link outside the workspace without asking the server', async () => {
    at('?path=/etc/passwd');
    render(<Files />);
    expect((await screen.findByRole('alert')).textContent).toContain('That path is outside /home/dev.');
    expect(mocks.statFile).not.toHaveBeenCalled();
    expect(mocks.listFiles).not.toHaveBeenCalled();
  });

  it('offers Retry when a load hangs instead of loading forever', async () => {
    vi.useFakeTimers();
    try {
      mocks.statFile.mockReturnValue(new Promise(() => {}));
      at('?path=sub');
      render(<Files />);
      expect(screen.queryByText(/taking longer than usual/)).toBeNull();
      await act(() => { vi.advanceTimersByTime(SLOW_AFTER_MS); });
      expect(screen.getByText(/taking longer than usual/)).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
      expect(mocks.statFile).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('drops a late answer for a folder the user already left', async () => {
    let answerA: (s: FileStat) => void = () => {};
    mocks.statFile.mockImplementation((p: string) => (p === 'a'
      ? new Promise<FileStat>((resolve) => { answerA = resolve; })
      : Promise.resolve({ path: p, kind: 'dir', dir: p })));
    mocks.listFiles.mockImplementation((p: string) => Promise.resolve({ path: p, entries: [entry(`${p}-file`)] }));
    at('?path=a');
    render(<Files />);
    act(() => navigate('/files?path=b'));
    await screen.findByText('b-file');
    await act(async () => answerA({ path: 'a', kind: 'dir', dir: 'a' }));
    expect(screen.queryByText('a-file')).toBeNull();
    expect(screen.getByText('b-file')).toBeTruthy();
  });

  it('filters the folder as you type and says when nothing matches', async () => {
    mocks.listFiles.mockResolvedValue({ path: '', entries: [entry('alpha.txt'), entry('beta.txt')] });
    render(<Files />);
    await screen.findByText('beta.txt');
    const box = screen.getByLabelText('Filter this folder or open a path');
    fireEvent.input(box, { target: { value: 'alp' } });
    expect(screen.queryByText('beta.txt')).toBeNull();
    expect(screen.getByText('alpha.txt')).toBeTruthy();
    fireEvent.input(box, { target: { value: 'zzz' } });
    expect(screen.getByText(/No items match/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }));
    expect(screen.getByText('beta.txt')).toBeTruthy();
  });

  it('jumps to a pasted /home/dev path on Enter', async () => {
    render(<Files />);
    const box = await screen.findByLabelText('Filter this folder or open a path');
    fireEvent.input(box, { target: { value: '/home/dev/.credentials' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(currentSearch.value).toBe('?path=.credentials');
  });

  it('explains why a path outside the workspace cannot be opened', async () => {
    render(<Files />);
    const box = await screen.findByLabelText('Filter this folder or open a path');
    fireEvent.input(box, { target: { value: '/etc/hosts' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(screen.getByRole('alert').textContent).toBe('Only paths inside /home/dev can be opened.');
    expect(currentSearch.value).toBe('');
  });
});

describe('describeFilesError (#940)', () => {
  it.each([
    [new ApiError('path escapes /home/dev', 400, { code: 'outside_home' }), 'That path is outside /home/dev.', false],
    [new ApiError('not a file', 404, null), "This location isn't available.", false],
    [new ApiError('Bad Gateway', 502, '<html>'), "Couldn't read this folder.", true],
    [new ApiError('Session expired — redirecting to sign in.', 401, null), 'Session expired — redirecting to sign in.', true],
    [new Error('boom'), 'Something went wrong loading this folder.', true],
  ])('%s', (err, message, canRetry) => {
    expect(describeFilesError(err)).toEqual({ message, canRetry });
  });
});

describe('Files ?find= (a chat link to a bare file name)', () => {
  const match = (path: string, mtime = 1_700_000_000) => ({ path, kind: 'file' as const, size: 5, mtime });

  // A block body: a beforeEach that returns the mock has vitest call it as a
  // cleanup hook, which throws once the mock rejects.
  beforeEach(() => {
    mocks.findFiles.mockReset();
  });

  it('opens the only match straight away, replacing the search in history', async () => {
    mocks.findFiles.mockResolvedValue({ name: 'NOTE-v1.md', matches: [match('jobs/NOTE-v1.md')], truncated: false });
    at('?find=NOTE-v1.md');
    const push = vi.spyOn(window.history, 'pushState');
    const replace = vi.spyOn(window.history, 'replaceState');
    try {
      render(<Files />);
      await waitFor(() => expect(currentSearch.value).toBe('?path=jobs/NOTE-v1.md'));
      expect(mocks.findFiles).toHaveBeenCalledWith('NOTE-v1.md');
      // Replaced, not pushed: Back returns to the chat, not to the search.
      expect(replace).toHaveBeenCalledWith({}, '', '/files?path=jobs/NOTE-v1.md');
      expect(push).not.toHaveBeenCalled();
    } finally {
      push.mockRestore();
      replace.mockRestore();
    }
  });

  it('offers a single match as a picker when the search stopped early', async () => {
    mocks.findFiles.mockResolvedValue({ name: 'NOTE-v1.md', matches: [match('jobs/NOTE-v1.md')], truncated: true });
    at('?find=NOTE-v1.md');
    render(<Files />);
    const only = await screen.findByRole('button', { name: /jobs\/NOTE-v1\.md/ });
    expect(screen.getByText(/1 item is named/)).toBeTruthy();
    expect(screen.getByText(/the search stopped early/)).toBeTruthy();
    expect(currentSearch.value).toBe('?find=NOTE-v1.md');
    fireEvent.click(only);
    expect(currentSearch.value).toBe('?path=jobs/NOTE-v1.md');
  });

  it('says so when the search itself fails', async () => {
    mocks.findFiles.mockRejectedValue(new ApiError('File search is not available.', 503, null));
    at('?find=NOTE-v1.md');
    render(<Files />);
    expect((await screen.findByRole('alert')).textContent)
      .toContain("Couldn't search for NOTE-v1.md: File search is not available.");
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(currentSearch.value).not.toContain('find=');
  });

  it('can be dismissed while searching, and ignores the late answer', async () => {
    let answer: (r: unknown) => void = () => {};
    mocks.findFiles.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    at('?find=NOTE-v1.md');
    render(<Files />);
    await screen.findByText(/Looking for/);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    const dismissedAt = currentSearch.value;
    expect(dismissedAt).not.toContain('find=');
    await act(async () => {
      answer({ name: 'NOTE-v1.md', matches: [match('jobs/NOTE-v1.md')], truncated: false });
    });
    expect(currentSearch.value).toBe(dismissedAt);
    expect(screen.queryByText(/Looking for/)).toBeNull();
  });

  it('announces the picker line, not the whole list', async () => {
    mocks.findFiles.mockResolvedValue({
      name: 'README.md', matches: [match('a/README.md'), match('b/README.md')], truncated: false,
    });
    at('?find=README.md');
    const { container } = render(<Files />);
    await screen.findByRole('button', { name: /a\/README\.md/ });
    const notice = container.querySelector('.files-find') as HTMLElement;
    expect(notice.hasAttribute('role')).toBe(false);
    expect(notice.querySelector('.files-notice-text')?.getAttribute('role')).toBe('status');
  });

  it('never shows the last search’s result for a new name', async () => {
    mocks.findFiles.mockResolvedValueOnce({
      name: 'README.md', matches: [match('a/README.md'), match('b/README.md')], truncated: false,
    });
    mocks.findFiles.mockReturnValueOnce(new Promise(() => {}));
    const seen: string[] = [];
    function Probe({ search }: { search: string }) {
      const s = useFileFind(search);
      seen.push(s.status === 'idle' ? 'idle' : `${s.status}:${s.name}`);
      return null;
    }
    const { rerender } = render(<Probe search="?find=README.md" />);
    await waitFor(() => expect(seen.at(-1)).toBe('several:README.md'));
    const from = seen.length;
    rerender(<Probe search="?find=other.md" />);
    await act(async () => {});
    expect(seen.slice(from).every((s) => s === 'searching:other.md')).toBe(true);
  });

  it('offers a picker when several files share the name', async () => {
    mocks.findFiles.mockResolvedValue({
      name: 'README.md', matches: [match('a/README.md'), match('b/README.md')], truncated: false,
    });
    at('?find=README.md');
    render(<Files />);
    const first = await screen.findByRole('button', { name: /a\/README\.md/ });
    expect(screen.getByRole('button', { name: /b\/README\.md/ })).toBeTruthy();
    expect(screen.getByText(/2 items are named/)).toBeTruthy();
    fireEvent.click(first);
    expect(currentSearch.value).toBe('?path=a/README.md');
  });

  it('says so when nothing has that name', async () => {
    mocks.findFiles.mockResolvedValue({ name: 'gone.docx', matches: [], truncated: false });
    at('?find=gone.docx');
    render(<Files />);
    expect(await screen.findByText(/No file named/)).toBeTruthy();
    expect(currentSearch.value).toBe('?find=gone.docx');
  });

  it('never asks the server for a name with a folder in it', async () => {
    at('?find=../etc/passwd');
    render(<Files />);
    await act(async () => {});
    expect(mocks.findFiles).not.toHaveBeenCalled();
  });
});

