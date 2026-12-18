import { apiGet, apiPost, apiDelete } from './client';

// User-configured remote GPU servers (Settings -> GPU, issue #1072).
// Shapes match charts/workspace/handlers/settings.py and gpu_registry.py.

export interface GpuHardwareInfo {
  name: string;
  memory_total_mb: number;
  memory_free_mb: number;
  driver: string;
}

export interface GpuProbeResult {
  ok: boolean;
  checked_at: string;
  latency_ms?: number | null;
  gpus: GpuHardwareInfo[];
  cuda_available: boolean;
  torch_info: string;
  api_ok?: boolean | null;
  api_models: string[];
  error: string;
}

export interface GpuServerEntry {
  name: string;
  host: string;
  port: number;
  username: string;
  remote_workdir: string;
  api_base_url: string;
  has_ssh_key: boolean;
  has_api_key: boolean;
  // Redacted last-4 hint (e.g. "…9876"), never the raw secret.
  api_key_hint: string;
  is_default: boolean;
  ssh_alias: string;
  last_probe: GpuProbeResult | null;
}

export interface GpuServerInput {
  name: string;
  host?: string;
  port?: number;
  username?: string;
  // Write-only on input: blank when editing preserves the stored key/token.
  ssh_key?: string;
  remote_workdir?: string;
  api_base_url?: string;
  api_key?: string;
  is_default?: boolean;
}

export const listGpuServers = () =>
  apiGet<{ servers: GpuServerEntry[] }>('/api/gpu-servers');

export const saveGpuServer = (entry: GpuServerInput) =>
  apiPost<{ ok: true; name: string; servers: GpuServerEntry[] }>('/api/gpu-servers', entry);

export const deleteGpuServer = (name: string) =>
  apiDelete<{ ok: true; servers: GpuServerEntry[] }>(`/api/gpu-servers/${encodeURIComponent(name)}`);

export const setDefaultGpuServer = (name: string) =>
  apiPost<{ ok: true; name: string; servers: GpuServerEntry[] }>(
    `/api/gpu-servers/${encodeURIComponent(name)}/default`,
    {},
  );

export const testGpuServer = (name: string) =>
  apiPost<{ ok: boolean; name: string; probe: GpuProbeResult; servers: GpuServerEntry[] }>(
    `/api/gpu-servers/${encodeURIComponent(name)}/test`,
    {},
  );
