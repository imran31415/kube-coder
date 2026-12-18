import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, vi } from 'vitest';
import type { GpuProbeResult, GpuServerEntry, GpuServerInput } from '../../api/gpuServers';

let servers: GpuServerEntry[] = [];
const saved: GpuServerInput[] = [];
const deleted: string[] = [];
const defaulted: string[] = [];
const tested: string[] = [];
let nextProbe: GpuProbeResult = {
  ok: true,
  checked_at: '2026-12-16T23:00:00Z',
  latency_ms: 42.5,
  gpus: [{ name: 'NVIDIA L4', memory_total_mb: 23034, memory_free_mb: 22000, driver: '550.90' }],
  cuda_available: true,
  torch_info: 'True 2.5.1+cu124',
  api_ok: null,
  api_models: [],
  error: '',
};

vi.mock('../../api/gpuServers', async (orig) => ({
  ...(await orig<typeof import('../../api/gpuServers')>()),
  listGpuServers: () => Promise.resolve({ servers }),
  saveGpuServer: (entry: GpuServerInput) => {
    saved.push(entry);
    const created: GpuServerEntry = {
      name: entry.name,
      host: entry.host || '',
      port: entry.port || 22,
      username: entry.username || 'root',
      remote_workdir: entry.remote_workdir || '',
      api_base_url: entry.api_base_url || '',
      has_ssh_key: Boolean(entry.ssh_key),
      has_api_key: Boolean(entry.api_key),
      api_key_hint: entry.api_key ? '…9999' : '',
      is_default: entry.is_default ?? true,
      ssh_alias: entry.host ? 'kc-gpu' : '',
      last_probe: null,
    };
    servers = [...servers.filter((s) => s.name !== entry.name), created];
    return Promise.resolve({ ok: true as const, name: entry.name, servers });
  },
  deleteGpuServer: (name: string) => {
    deleted.push(name);
    servers = servers.filter((s) => s.name !== name);
    return Promise.resolve({ ok: true as const, servers });
  },
  setDefaultGpuServer: (name: string) => {
    defaulted.push(name);
    servers = servers.map((s) => ({ ...s, is_default: s.name === name }));
    return Promise.resolve({ ok: true as const, name, servers });
  },
  testGpuServer: (name: string) => {
    tested.push(name);
    servers = servers.map((s) => (s.name === name ? { ...s, last_probe: nextProbe } : s));
    return Promise.resolve({ ok: nextProbe.ok, name, probe: nextProbe, servers });
  },
}));

import { GpuServersSection } from './GpuServersSection';

function makeEntry(over: Partial<GpuServerEntry> = {}): GpuServerEntry {
  return {
    name: 'runpod-l4',
    host: '203.0.113.10',
    port: 22022,
    username: 'ubuntu',
    remote_workdir: '/workspace',
    api_base_url: '',
    has_ssh_key: true,
    has_api_key: false,
    api_key_hint: '',
    is_default: true,
    ssh_alias: 'kc-gpu',
    last_probe: null,
    ...over,
  };
}

describe('GpuServersSection (#1072)', () => {
  beforeEach(() => {
    servers = [];
    saved.length = 0;
    deleted.length = 0;
    defaulted.length = 0;
    tested.length = 0;
  });

  it('lists configured GPU servers and runs live Test & probe', async () => {
    servers = [makeEntry()];
    render(<GpuServersSection />);
    expect(await screen.findByText('runpod-l4')).toBeInTheDocument();
    expect(screen.getByText(/ubuntu@203.0.113.10:22022/)).toBeInTheDocument();
    expect(screen.getByText('untested')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Test & probe'));
    await waitFor(() => expect(tested).toEqual(['runpod-l4']));
    expect(await screen.findByText(/NVIDIA L4 · 22 GB/)).toBeInTheDocument();
    expect(screen.getByText('CUDA ready')).toBeInTheDocument();
  });

  it('adds a new GPU server from the form', async () => {
    render(<GpuServersSection />);
    fireEvent.input(screen.getByPlaceholderText(/Name/), { target: { value: 'lambda-a100' } });
    fireEvent.input(screen.getByPlaceholderText(/SSH host/), { target: { value: '198.51.100.42' } });
    fireEvent.input(screen.getByPlaceholderText(/Port/), { target: { value: '2222' } });
    fireEvent.input(screen.getByPlaceholderText(/SSH username/), { target: { value: 'ubuntu' } });
    fireEvent.input(screen.getByPlaceholderText(/SSH private key/), {
      target: { value: '-----BEGIN OPENSSH PRIVATE KEY-----\nTEST\n-----END OPENSSH PRIVATE KEY-----' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Add GPU server/i }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]).toMatchObject({
      name: 'lambda-a100',
      host: '198.51.100.42',
      port: 2222,
      username: 'ubuntu',
    });
  });

  it('switches default GPU server', async () => {
    servers = [
      makeEntry({ name: 'gpu-a', is_default: true }),
      makeEntry({ name: 'gpu-b', is_default: false, ssh_alias: 'kc-gpu-gpu-b' }),
    ];
    render(<GpuServersSection />);
    expect(await screen.findByText('gpu-b')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Set default'));
    await waitFor(() => expect(defaulted).toEqual(['gpu-b']));
  });
});
