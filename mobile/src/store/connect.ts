/**
 * Connecting the app to a workspace: from onboarding's form, or from the
 * dashboard's "Open in app" link (#963).
 *
 * One rule for both: a failed connection never leaves the app worse off. The
 * previous connection (or the demo) comes back, and push stays registered
 * with whichever workspace the app ends up on.
 *
 * No React Native imports: the confirm/notice UI is passed in
 * (src/util/connectPrompt.ts), so this runs in the node-side vitest.
 */
import { ApiError, claimPairing, ping } from '../api/client';
import { registerForPush, unregisterForPush } from '../push/notifications';
import { hostLabel, isConnectLink, parseConnectLink } from '../util/connectLink';
import { validateHost } from '../util/urlPolicy';
import { enterDemoMode, exitDemoMode, getConfig, isDemoMode, saveConnection } from './config';
import { getItem, setItem } from './storage';

export interface ConnectUi {
  /** "Connect to this workspace?" Resolves true to go ahead. `replaces` names
   *  the workspace the app is connected to now, if any. */
  confirm(host: string, replaces: string): Promise<boolean>;
  /** One short line and OK. */
  tell(message: string): void;
}

/** Android hands the launch link to every getInitialURL, even after it was
 *  handled; the last code handled is kept so it is never acted on twice. */
const LAST_CODE_KEY = 'kc.lastConnectCode';
const INVALID_LINK = 'This isn’t a valid KubeCoder link.';

/**
 * Save and check a connection. Throws the connection error after putting the
 * previous connection (or the demo) back.
 */
export async function connectWorkspace(host: string, token: string): Promise<void> {
  const policy = validateHost(host, 'workspace');
  if (!policy.ok) throw new Error(policy.reason ?? 'Insecure host');
  if (!token.trim()) throw new Error('Paste your API token');
  const fromDemo = isDemoMode();
  // The demo keeps the real connection apart; leaving it shows what that is.
  if (fromDemo) await exitDemoMode();
  const previous = { host: getConfig().host, token: getConfig().token };
  const next = policy.url ?? host;
  // Push goes to one workspace: stop the old one sending here first, while
  // the client still points at it.
  if (previous.host && previous.host !== next) await unregisterForPush();
  await saveConnection(next, token);
  try {
    await ping();
  } catch (e) {
    await saveConnection(previous.host, previous.token);
    if (fromDemo) await enterDemoMode();
    else if (previous.host) void registerForPush();
    throw e;
  }
  void registerForPush();
}

/**
 * Handle a link the app was opened with. Returns false when it isn't a
 * connect link (someone else's to handle). Always asks before connecting:
 * any web page can open this link with a host of its choosing.
 */
export async function handleConnectLink(url: string, ui: ConnectUi): Promise<boolean> {
  if (!isConnectLink(url)) return false;
  const link = parseConnectLink(url);
  if (!link) {
    ui.tell(INVALID_LINK);
    return true;
  }
  if ((await getItem(LAST_CODE_KEY)) === link.code) return true;
  await setItem(LAST_CODE_KEY, link.code);

  const current = getConfig();
  const replaces = current.host && !isDemoMode(current) && current.host !== link.host ? hostLabel(current.host) : '';
  if (!(await ui.confirm(hostLabel(link.host), replaces))) return true;
  try {
    const token = await claimPairing(link.host, link.code);
    await connectWorkspace(link.host, token);
  } catch (e) {
    // claimPairing's own failures are already one line; anything else is the
    // connection check failing right after a good claim.
    const own = e instanceof ApiError && (e.code === 'pairing_expired' || e.code === 'unreachable');
    ui.tell(own ? (e as ApiError).message : `Couldn't reach ${hostLabel(link.host)}. Try again.`);
  }
  return true;
}
