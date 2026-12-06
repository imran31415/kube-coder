/**
 * Which section of the Apps screen a row belongs to (#998), from the `kind`
 * the server's probe attaches to `/api/apps` rows (#988).
 *
 * Mirrors the web dashboard's `appSection`/`kindReason`
 * (charts/workspace/web/src/api/apps.ts) so both clients group the same
 * workspace the same way. Pure — no react-native imports — so the node-side
 * vitest covers it.
 */
import type { AppEntry, AppKind } from '../api/types';

/** `web` = Web apps, `other` = Other services, `internal` = Agent & tool
 *  internals. */
export type AppSection = 'web' | 'other' | 'internal';

/** A pin always makes a row a web app: pinning is the user saying "this is
 *  viewable". A row from a server that does not classify (no `kind`) is one
 *  too, which is how every row looked before #988. */
export function appSection(app: AppEntry): AppSection {
  if (app.pinned) return 'web';
  if (app.kind === 'agent') return 'internal';
  if (app.kind === 'http' || app.kind === 'tcp') return 'other';
  return 'web';
}

/** Only a running web app has anything to open. */
export function isOpenable(app: AppEntry): boolean {
  return appSection(app) === 'web' && app.status === 'running';
}

/** One line on what is behind a port. */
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

export interface GroupedApps {
  web: AppEntry[];
  other: AppEntry[];
  internal: AppEntry[];
}

/** Split `apps` into the three sections. Web apps run first, then
 *  pinned-but-stopped (the order the flat list used); the other two sections
 *  are by port. Does not mutate `apps`. */
export function groupApps(apps: AppEntry[]): GroupedApps {
  const out: GroupedApps = { web: [], other: [], internal: [] };
  for (const a of apps) out[appSection(a)].push(a);
  out.web.sort(
    (a, b) => Number(b.status === 'running') - Number(a.status === 'running') || a.port - b.port,
  );
  out.other.sort((a, b) => a.port - b.port);
  out.internal.sort((a, b) => a.port - b.port);
  return out;
}
