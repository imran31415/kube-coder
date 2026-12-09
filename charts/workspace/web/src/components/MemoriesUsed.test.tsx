import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { describe, expect, it, vi } from 'vitest';
import { MemoriesUsed } from './MemoriesUsed';
import type { MemoryTrace, UsedMemory } from '../api/memory';

// #955: the memories a Build or chat used, grouped by how, in plain words.

const mem = (key: string, via: UsedMemory['via'], extra: Partial<UsedMemory> = {}): UsedMemory => ({
  namespace: 'project.kc', key, via, uses: { [via]: 1 }, last_at: 1, deleted: false, ...extra,
});
const trace = (...memories: UsedMemory[]): MemoryTrace => ({ memories, total: memories.length });

describe('MemoriesUsed', () => {
  it('groups by how each memory was used, in a fixed order, with links', async () => {
    render(<MemoriesUsed load={async () => trace(
      mem('notes', 'write'),
      mem('auth_flow', 'recall', { uses: { recall: 2, search_hit: 1 } }),
      mem('deploy', 'inject'),
    )} />);
    await screen.findByText('Given at start');
    const labels = [...document.querySelectorAll('.mu-label')].map((n) => n.textContent);
    expect(labels).toEqual(['Given at start', 'Looked up', 'Saved']);
    const link = screen.getByRole('link', { name: 'auth_flow' });
    expect(link.getAttribute('href')).toContain('/memory?namespace=project.kc&key=auth_flow');
    expect(link.getAttribute('title')).toBe('project.kc.auth_flow');
    expect(screen.getByText('×2')).toBeInTheDocument();
    // No jargon on screen.
    expect(document.body.textContent).not.toMatch(/inject|recall|search_hit|via/);
  });

  it('lists a memory the agent only rated under "Rated" (#956)', async () => {
    render(<MemoriesUsed load={async () => trace(
      mem('deploy', 'recall', { uses: { recall: 1, feedback: 1 } }),
      mem('stale_note', 'feedback'),
    )} />);
    await screen.findByText('Rated');
    const labels = [...document.querySelectorAll('.mu-label')].map((n) => n.textContent);
    expect(labels).toEqual(['Looked up', 'Rated']);
    expect(screen.getByRole('link', { name: 'stale_note' })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/feedback/);
  });

  it('keeps search hits behind one toggle', async () => {
    render(<MemoriesUsed load={async () => trace(
      mem('deploy', 'recall'), mem('a', 'search_hit'), mem('b', 'search_hit'),
    )} />);
    const toggle = await screen.findByRole('button', { name: 'Show 2 from searches' });
    expect(screen.queryByRole('link', { name: 'a' })).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText('In searches')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'a' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Hide searches' })).toHaveAttribute('aria-expanded', 'true');
  });

  it('shows a deleted memory without a link', async () => {
    render(<MemoriesUsed load={async () => trace(mem('old', 'recall', { deleted: true }))} />);
    expect(await screen.findByText('old (deleted)')).toBeInTheDocument();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('says so when nothing was used, or stays silent without emptyText', async () => {
    const { unmount } = render(<MemoriesUsed load={async () => trace()} emptyText="None used" />);
    expect(screen.getByText('Loading memories…')).toBeInTheDocument();
    expect(await screen.findByText('None used')).toBeInTheDocument();
    unmount();
    const { container } = render(<MemoriesUsed load={async () => trace()} title="Memories used" />);
    await waitFor(() => expect(container.innerHTML).toBe(''));
  });

  it('shows one line and a Retry that loads again', async () => {
    const load = vi.fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(trace(mem('deploy', 'recall')));
    render(<MemoriesUsed load={load} title="Memories used" />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain("Couldn't load memories.");
    expect(alert.textContent).not.toContain('boom');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('link', { name: 'deploy' })).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('loads again when reloadKey changes, and keeps showing the last list meanwhile', async () => {
    const load = vi.fn()
      .mockResolvedValueOnce(trace(mem('first', 'recall')))
      .mockResolvedValueOnce(trace(mem('second', 'recall')));
    const { rerender } = render(<MemoriesUsed load={load} reloadKey="running" />);
    await screen.findByRole('link', { name: 'first' });
    rerender(<MemoriesUsed load={load} reloadKey="done" />);
    expect(screen.getByRole('link', { name: 'first' })).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'second' })).toBeInTheDocument();
  });
});
