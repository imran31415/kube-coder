/**
 * Connection config: the workspace host URL and the Bearer API token, plus a
 * "mock" flag for demo mode. Backed by secure storage on native (token) and
 * AsyncStorage (host/flags).
 *
 * Demo mode (`mock`) serves every API call from src/mock with no network. It is
 * reachable two ways: at build time (EXPO_PUBLIC_MOCK=1, the screenshot/web
 * build) and at RUNTIME from onboarding's "Try the demo" button, which is how
 * an App Store reviewer with no workspace sees every feature (App Review
 * 2.1(a)). The runtime choice is persisted, so it survives a restart, and
 * Settings → "Exit demo mode" returns to host/token entry.
 *
 * A tiny pub/sub lets React screens re-render when config changes without
 * pulling in a heavier state library.
 */
import { isDesktop } from '../desktop/bridge';
import { getItem, getSecret, setItem, setSecret, deleteSecret } from './storage';

const HOST_KEY = 'kc.apiBase';
const TOKEN_KEY = 'kc.devToken';
// Optional SECOND connection: an admin controller (list/start/stop workspaces,
// capacity). Fully independent of the workspace connection — different host +
// token, its own reveal flow. Absent by default; the Controller tab only
// appears once both are set.
const CTRL_HOST_KEY = 'kc.controllerBase';
const CTRL_TOKEN_KEY = 'kc.controllerToken';
// Settings → Notifications (#685). A preference of this phone, not of the
// connection, so disconnecting or switching workspaces leaves it as it was.
// Stored as '0' / '1'; anything else (including never set) means on.
const PUSH_KEY = 'kc.pushEnabled';
// Runtime demo mode ('1' = on). Kept apart from the real host/token, which
// demo mode never reads or writes: leaving the demo restores whatever real
// connection was saved (normally none, so the user lands on onboarding).
const DEMO_MODE_KEY = 'kc.demoMode';

// The placeholder connection demo mode runs under. Nothing is ever sent to
// these: every client call short-circuits on `mock` before it builds a URL.
// `.invalid` (RFC 2606) can never resolve, so a call that slipped through would
// fail at once instead of reaching a stranger's server.
export const MOCK_HOST = 'https://demo.kube-coder.invalid';
export const MOCK_CONTROLLER_HOST = 'https://controller.kube-coder.invalid';

// The project's public, read-only demo workspace (AUTH_MODE=none) — reached via
// the "Explore the public demo" button on onboarding. Override for a fork with
// EXPO_PUBLIC_DEMO_HOST. Shared so onboarding can connect to it and Settings can
// recognise a demo connection (and offer a clear way back to host/token entry).
export const DEMO_HOST = (
  process.env.EXPO_PUBLIC_DEMO_HOST || 'https://demo-public.dev.scalebase.io'
).replace(/\/+$/, '');

/** True when the given host is the public demo (saveConnection strips the trailing slash). */
export function isDemoHost(host: string): boolean {
  return !!host && host.replace(/\/+$/, '') === DEMO_HOST;
}

export interface Config {
  host: string; // e.g. https://imran.kube-coder.example.com  ('' when unset)
  token: string; // Bearer token ('' when unset)
  controllerHost: string; // admin controller host ('' when unset)
  controllerToken: string; // admin controller Bearer token ('' when unset)
  mock: boolean; // demo mode — serve fake data, no network
  pushEnabled: boolean; // OS push notifications on this phone (default on)
  loaded: boolean; // hydrated from storage yet?
}

/** True when a controller connection is available (both host + token, or mock).
 *  Gates the Controller tab + API calls. Never in the desktop app outside the
 *  demo (#833): its core reaches only the connected workspace. */
export function hasController(c: Config = state): boolean {
  if (c.mock) return true;
  return !isDesktop() && !!c.controllerHost && !!c.controllerToken;
}

// EXPO_PUBLIC_MOCK=1 forces demo mode at build time (screenshot/web build).
const FORCE_MOCK = process.env.EXPO_PUBLIC_MOCK === '1';

// EXPO_PUBLIC_HOST + EXPO_PUBLIC_TOKEN pre-seed a real connection at launch,
// skipping onboarding — for CI/e2e, a kiosk device, or a quick local test.
// Both must be set; the token comes from the env, never hardcoded. Ignored when
// mock mode is on.
const FORCE_HOST = (process.env.EXPO_PUBLIC_HOST ?? '').trim().replace(/\/+$/, '');
const FORCE_TOKEN = (process.env.EXPO_PUBLIC_TOKEN ?? '').trim();
const FORCE_CONN = !FORCE_MOCK && !!FORCE_HOST && !!FORCE_TOKEN;

/** The demo connection, layered over `base` (which keeps pushEnabled). The
 *  demo shows the Controller tab from mock data too. */
function demoState(base: Config): Config {
  return {
    ...base,
    host: MOCK_HOST,
    token: 'demo-token',
    controllerHost: MOCK_CONTROLLER_HOST,
    controllerToken: 'demo-controller-token',
    mock: true,
    loaded: true,
  };
}

const EMPTY: Config = {
  host: FORCE_CONN ? FORCE_HOST : '',
  token: FORCE_CONN ? FORCE_TOKEN : '',
  // Real launches start without a controller until the user adds one.
  controllerHost: '',
  controllerToken: '',
  mock: false,
  // Until hydrate() reads the saved choice — which it does even for a seeded
  // build, so a kiosk phone that switched push off stays off.
  pushEnabled: true,
  loaded: FORCE_CONN, // a seeded build needs no async hydration
};

let state: Config = FORCE_MOCK ? demoState(EMPTY) : EMPTY;

type Listener = (c: Config) => void;
const listeners = new Set<Listener>();

function emit() {
  for (const l of listeners) l(state);
}

export function getConfig(): Config {
  return state;
}

export function subscribe(l: Listener): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

export async function hydrate(): Promise<void> {
  if (state.loaded) {
    // A mock or pre-seeded build has its connection already, but the
    // Notifications switch is still the phone's own saved choice.
    if ((await getItem(PUSH_KEY)) === '0' && state.pushEnabled) {
      state = { ...state, pushEnabled: false };
      emit();
    }
    return;
  }
  state = await readStored();
  emit();
}

/** The saved connection as the next launch would see it: demo mode when its
 *  flag is set, otherwise the real host/token (possibly empty → onboarding). */
async function readStored(): Promise<Config> {
  const [host, token, ctrlHost, ctrlToken, push, demo] = await Promise.all([
    getItem(HOST_KEY),
    getSecret(TOKEN_KEY),
    getItem(CTRL_HOST_KEY),
    getSecret(CTRL_TOKEN_KEY),
    getItem(PUSH_KEY),
    getItem(DEMO_MODE_KEY),
  ]);
  const real: Config = {
    host: host ?? '',
    token: token ?? '',
    controllerHost: ctrlHost ?? '',
    controllerToken: ctrlToken ?? '',
    mock: false,
    pushEnabled: push !== '0',
    loaded: true,
  };
  return demo === '1' ? demoState(real) : real;
}

/** Switch to demo mode: sample data, no network, no account. Persisted, so the
 *  app reopens in the demo until the user exits it from Settings. */
export async function enterDemoMode(): Promise<void> {
  state = demoState(state);
  emit();
  await setItem(DEMO_MODE_KEY, '1');
}

/** Leave demo mode and go back to the saved real connection — normally none,
 *  which lands on onboarding's host/token entry. Also leaves a build-time
 *  (EXPO_PUBLIC_MOCK) demo for this session. */
export async function exitDemoMode(): Promise<void> {
  await setItem(DEMO_MODE_KEY, '');
  state = await readStored();
  emit();
}

/** True when the app is showing demo data rather than a real workspace. */
export function isDemoMode(c: Config = state): boolean {
  return c.mock;
}

/** Save the Notifications switch. The in-memory value flips BEFORE the write,
 *  so a registration already in flight sees "off" at its next check rather
 *  than after storage settles. */
export async function setPushEnabled(on: boolean): Promise<void> {
  state = { ...state, pushEnabled: on };
  emit();
  await setItem(PUSH_KEY, on ? '1' : '0');
}

export async function saveConnection(host: string, token: string): Promise<void> {
  const cleanHost = host.trim().replace(/\/+$/, '');
  const cleanToken = token.trim();
  await Promise.all([setItem(HOST_KEY, cleanHost), setSecret(TOKEN_KEY, cleanToken)]);
  state = { ...state, host: cleanHost, token: cleanToken, loaded: true };
  emit();
}

export async function clearConnection(): Promise<void> {
  // Disconnecting also ends demo mode, so no path out of Settings can leave
  // the app stuck in the demo.
  await Promise.all([setItem(HOST_KEY, ''), deleteSecret(TOKEN_KEY), setItem(DEMO_MODE_KEY, '')]);
  state = state.mock
    ? { ...state, host: '', token: '', controllerHost: '', controllerToken: '', mock: false, loaded: true }
    : { ...state, host: '', token: '', loaded: true };
  emit();
}

export async function saveControllerConnection(host: string, token: string): Promise<void> {
  const cleanHost = host.trim().replace(/\/+$/, '');
  const cleanToken = token.trim();
  await Promise.all([setItem(CTRL_HOST_KEY, cleanHost), setSecret(CTRL_TOKEN_KEY, cleanToken)]);
  state = { ...state, controllerHost: cleanHost, controllerToken: cleanToken };
  emit();
}

export async function clearControllerConnection(): Promise<void> {
  await Promise.all([setItem(CTRL_HOST_KEY, ''), deleteSecret(CTRL_TOKEN_KEY)]);
  state = { ...state, controllerHost: '', controllerToken: '' };
  emit();
}

export function isConfigured(): boolean {
  return state.mock || (!!state.host && !!state.token);
}
