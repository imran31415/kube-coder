import { apiGet, apiPost, apiDelete, authPrefix } from './client';

/** One row on the Applications page. */
export interface AppEntry {
  port: number;
  /** Pinned name, or empty string for an auto-discovered entry. */
  name: string;
  pinned: boolean;
  /** "running" (listening now), "stopped" (pinned but not listening),
   *  or "blocked" (pinned, but the port is reserved for the workspace). */
  status: 'running' | 'stopped' | 'blocked';
  /** Server-side flag — true means "pass /api/app-proxy/<port> through
   *  to the upstream as-is". Used for Vite-style apps configured with a
   *  --base prefix matching the proxy path. */
  strip_prefix: boolean;
  /** Bind address from /proc/net/tcp, e.g. "127.0.0.1" or "0.0.0.0". */
  addr: string;
  /** What is behind a listening port (#988), from an HTTP probe and /proc:
   *  "web" serves a page, "http" speaks HTTP but serves no page, "tcp"
   *  gave no HTTP answer, "agent" is an agent CLI's own port. null when the
   *  row is not listening; absent from servers older than #988. */
  kind?: AppKind | null;
  /** The process holding the socket, when the server can see it. */
  owner?: AppOwner | null;
}

export type AppKind = 'web' | 'http' | 'tcp' | 'agent';

export interface AppOwner {
  pid: number;
  /** /proc/<pid>/comm, e.g. "node", "python3", "claude". */
  comm: string;
}

/** Which section of the Apps page a row belongs to. A pin always makes a
 *  row a web app: pinning is the user saying "this is viewable". A row
 *  from a server that does not classify (no `kind`) is treated as one too,
 *  which is how every row looked before #988. */
export type AppSection = 'web' | 'other' | 'internal';

export function appSection(app: AppEntry): AppSection {
  if (app.pinned) return 'web';
  if (app.kind === 'agent') return 'internal';
  if (app.kind === 'http' || app.kind === 'tcp') return 'other';
  return 'web';
}

/** One line on why a port is not offered as a web app. */
export function kindReason(kind: AppKind | null | undefined): string {
  switch (kind) {
    case 'web':
      return 'serves a web page';
    case 'http':
      return 'speaks HTTP but serves no page';
    case 'tcp':
      return 'not HTTP';
    case 'agent':
      return "an agent's own port";
    default:
      return '';
  }
}

export interface AppsListResponse {
  apps: AppEntry[];
  /** When non-null, the server is refusing to render embedded apps —
   *  typically because AUTH_MODE != oauth2, which means iframe
   *  sub-resource requests can't authenticate. The SPA surfaces this
   *  string as a banner instead of pretending the feature works. */
  unavailable_reason: string | null;
  auth_mode: string;
}

export interface PinRequest {
  port: number;
  name: string;
  strip_prefix?: boolean;
}

export const listApps = () => apiGet<AppsListResponse>('/api/apps');

export const pinApp = (req: PinRequest) =>
  apiPost<{ ok: true; pin: { port: number; name: string; strip_prefix: boolean } }>(
    '/api/apps/pins',
    req,
  );

export const unpinApp = (port: number) =>
  apiDelete<{ ok: true; removed: boolean }>(`/api/apps/pins/${port}`);

/** Path the proxy lives at — used for iframe src + "open in new tab".
 *  Uses the deployment's auth prefix (/oauth behind oauth2, empty under basic
 *  auth) so cookie/basic auth attaches against the right ingress. */
export const proxyUrl = (port: number, suffix = '/') =>
  `${authPrefix()}/api/app-proxy/${port}${suffix.startsWith('/') ? suffix : `/${suffix}`}`;
