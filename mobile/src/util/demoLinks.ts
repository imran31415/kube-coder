/**
 * What demo mode does with a link the user taps (App Review 2.1(a)).
 *
 *   'open'        not in demo mode: open it, exactly as before
 *   'workspace'   a link into the demo's placeholder workspace (*.invalid),
 *                 which has no server behind it: explain instead of opening
 *   'ask'         any other link in demo mode: it comes from sample data and
 *                 may point at a page that does not exist, so say so first
 *
 * Pure (no react-native imports) so the node-side vitest covers it.
 */
export type DemoLinkKind = 'open' | 'workspace' | 'ask';

export function demoLinkKind(url: string, mock: boolean): DemoLinkKind {
  if (!mock) return 'open';
  let host = '';
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return 'ask';
  }
  if (host === 'invalid' || host.endsWith('.invalid')) return 'workspace';
  return 'ask';
}
