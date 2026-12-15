import { apiGet, apiPost } from './client';

export type HarnessState =
  | 'installed'
  | 'outdated'
  | 'image'
  | 'available'
  | 'installing';

export interface HarnessStatus {
  id: string;
  title: string;
  assistants: string[];
  bins: string[];
  pinned_version: string;
  installed_version: string | null;
  image_provided: boolean;
  state: HarnessState;
  installing?: boolean;
  log?: string;
  error?: string | null;
}

export const listHarnesses = () =>
  apiGet<{ harnesses: HarnessStatus[] }>('/api/harnesses').then((r) => r.harnesses);

export const installHarness = (id: string) =>
  apiPost<{ ok: true; harness: HarnessStatus }>(`/api/harnesses/${encodeURIComponent(id)}/install`);
