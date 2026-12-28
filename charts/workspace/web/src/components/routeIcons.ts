import type { IconName } from './Icon';

/**
 * The icon for each destination, shared by the Rail and the narrow-screen
 * Workspace sheet so a place has the same icon everywhere. Under the Retro
 * skin every one of these has a pixel drawing (retroIcons.test.ts checks).
 */
export const ROUTE_ICONS: Record<string, IconName> = {
  '/hypervisor': 'hypervisor',
  '/tasks': 'tasks',
  '/pulls': 'pulls',
  '/usage': 'usage',
  '/desktop': 'desktop',
  '/mission': 'mission',
  '/board': 'board',
  '/factory': 'board',
  '/feed': 'feed',
  '/walkie': 'walkie',
  '/memory': 'memory',
  '/skills': 'skills',
  '/apps': 'apps',
  '/security': 'security',
  '/triggers': 'triggers',
  '/files': 'files',
  '/docs': 'docs',
  '/settings': 'settings',
};

/** Icons the Rail draws that are not a destination's. */
export const RAIL_CHROME_ICONS: readonly IconName[] = [
  'workspace',
  'disclosure-open',
  'disclosure-closed',
  'sidebar-collapse',
  'sidebar-expand',
];
