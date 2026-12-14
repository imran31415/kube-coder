import { signal } from '@preact/signals';
import { ApiError } from '../api/client';
import { subscribeEvents, type DashboardEvent } from '../api/events';
import {
  listScans,
  getScan,
  listScanTargets,
  createScan,
  stopScan,
  deleteScan,
  setFindingDisposition,
  getScanConnection,
  saveScanConnection,
  clearScanConnection,
  testScanConnection,
  startScanSignIn,
  submitScanSignIn,
  pollScanSignIn,
  cancelScanSignIn,
  signOutScanSubscription,
  isLiveScan,
  reportSavedText,
  retryBody,
  type ConnectionView,
  type CreateScanBody,
  type HostRefusal,
  type ScanDetail,
  type ScanSummary,
  type ScanTarget,
} from '../api/scans';
import { navigate } from './router';
import { pushToast } from './ui';

/**
 * Security scan state (#726).
 *
 * Two update paths, on purpose:
 *
 * * **Events** carry progress while a scan runs. The scanner rewrites its
 *   findings on every one it confirms, so `scan.finding` / `scan.usage` arrive
 *   continuously and the open scan is re-fetched when one lands for it.
 * * **A slow poll** is the safety net for when the stream is down. It only
 *   runs while something is live, because a finished scan never changes again
 *   and polling one is pure waste.
 *
 * Nothing here polls when there is no live scan and nothing is on screen.
 */

export const scans = signal<ScanSummary[]>([]);
export const scansLoaded = signal(false);

/**
 * The port a Scan button was pressed on, for the start form to pre-select.
 *
 * The Apps page used to `navigate('/security')` with nothing attached, so the
 * form fell back to "first reachable app" -- i.e. pressing Scan on port 8080
 * could open a form aimed at port 3000 and send real attack traffic there.
 * Consumed and cleared by the form so a later visit is not still aimed at an
 * app the user has moved on from.
 */
export const requestedPort = signal<number | null>(null);
export const scansError = signal<string | null>(null);

export const openScan = signal<ScanDetail | null>(null);
export const openScanError = signal<string | null>(null);

export const targets = signal<ScanTarget[]>([]);
/** True once the first target list has arrived, so the start card says
 *  "Looking for your app…" until then rather than "nothing is running". */
export const targetsLoaded = signal(false);
export const connection = signal<ConnectionView | null>(null);
export const connectionBusy = signal(false);
export const connectionResult = signal<{ ok: boolean; detail: string } | null>(null);

/** True once the surface is known to be unavailable on this workspace. */
export const scansDisabled = signal(false);

function describe(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** A 503 from every route means the deployment has scanning switched off. */
function noteDisabled(err: unknown): void {
  scansDisabled.value = /switched off/i.test(describe(err));
}

export async function loadScans(quiet = false): Promise<void> {
  try {
    const res = await listScans();
    scans.value = res.scans;
    scansError.value = null;
    scansDisabled.value = false;
  } catch (err) {
    noteDisabled(err);
    // Keep the last good list: a transient failure must not blank the page and
    // suggest the user's scan history disappeared.
    if (!quiet) scansError.value = describe(err);
  } finally {
    scansLoaded.value = true;
  }
}

let openScanSeq = 0;

/**
 * Load one scan's detail.
 *
 * Guarded by a sequence token, the same way `boards.ts` guards its review
 * read. Without it a late reply for the previously-open scan overwrites the
 * current one, and because the detail view only renders when
 * `scan.id === scanId` the page then sits on "Loading…" with nothing able to
 * recover it: the route effect will not re-run, and both the event handler
 * and the poll only ever refetch whichever scan is already in `openScan`.
 */
export async function loadScan(id: string, quiet = false): Promise<void> {
  const seq = ++openScanSeq;
  const stale = () => seq !== openScanSeq;
  try {
    const detail = await getScan(id);
    if (stale()) return;
    const before = openScan.value;
    openScan.value = detail;
    openScanError.value = null;
    // The scanner writes its report once, at the end. When that happens with
    // the scan on screen, say so and where the file is kept; a scan opened
    // after the fact shows the same in its report panel.
    if (before?.id === detail.id && !before.report && detail.report) {
      pushToast(reportSavedText(detail.report), { kind: 'success', ttl: 8000 });
    }
  } catch (err) {
    if (stale()) return;
    if (!quiet) openScanError.value = describe(err);
  }
}

/**
 * Read the apps a scan can check. The start card re-reads this every few
 * seconds (#1008), so a failed read keeps the last good list: one blip must
 * not flip the card back to "Waiting for your app" under the user's hand.
 * An app that really stopped is dropped by the next good answer.
 */
export async function loadTargets(): Promise<void> {
  try {
    targets.value = (await listScanTargets()).targets;
  } catch (err) {
    noteDisabled(err);
  } finally {
    targetsLoaded.value = true;
  }
}

export async function loadConnection(): Promise<void> {
  try {
    const before = connection.value?.install?.state;
    connection.value = await getScanConnection();
    scansDisabled.value = false;
    // A first connect saves mid-install, when the check can only say "still
    // being installed". So the real check runs here, the moment the install
    // lands, and a model that does not work is said before a scan is tried.
    if (before === 'installing' && connection.value.install?.state === 'ready'
        && connection.value.configured) {
      void testConnection();
    }
  } catch (err) {
    noteDisabled(err);
  }
}

export async function saveConnection(body: {
  model?: string;
  api_key?: string;
  api_base?: string;
}): Promise<boolean> {
  connectionBusy.value = true;
  connectionResult.value = null;
  try {
    connection.value = await saveScanConnection(body);
    return true;
  } catch (err) {
    connectionResult.value = { ok: false, detail: describe(err) };
    return false;
  } finally {
    connectionBusy.value = false;
  }
}

export async function forgetConnection(): Promise<void> {
  connectionBusy.value = true;
  try {
    connection.value = await clearScanConnection();
    connectionResult.value = null;
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 6000 });
  } finally {
    connectionBusy.value = false;
  }
}

export async function testConnection(): Promise<void> {
  connectionBusy.value = true;
  connectionResult.value = null;
  try {
    connectionResult.value = await testScanConnection();
  } catch (err) {
    connectionResult.value = { ok: false, detail: describe(err) };
  } finally {
    connectionBusy.value = false;
  }
}

// ---- subscription sign-in -------------------------------------------------

/** The link the user opens in their own browser, once a sign-in has begun. */
export const signInUrl = signal<string | null>(null);
export const signInError = signal<string | null>(null);
export const signInBusy = signal(false);

let signInPoll: number | null = null;

export function stopSignInPoll(): void {
  if (signInPoll !== null) window.clearInterval(signInPoll);
  signInPoll = null;
}

/**
 * Begin a subscription sign-in.
 *
 * This pod cannot receive the sign-in callback — the browser is on the user's
 * own machine — so the workspace hands over a link and then waits. Polling
 * starts here rather than when the user pastes, because the sign-in can also
 * fail before that (a link that never loaded, a session that died).
 */
export async function beginSignIn(): Promise<void> {
  signInBusy.value = true;
  signInError.value = null;
  try {
    const res = await startScanSignIn();
    signInUrl.value = res.url;
    stopSignInPoll();
    signInPoll = window.setInterval(() => void pollSignIn(), 2000);
  } catch (err) {
    signInError.value = describe(err);
  } finally {
    signInBusy.value = false;
  }
}

/** Hand over what the user pasted. Nothing here keeps a copy. */
export async function submitSignIn(redirect: string): Promise<void> {
  signInBusy.value = true;
  signInError.value = null;
  try {
    await submitScanSignIn(redirect);
  } catch (err) {
    signInError.value = describe(err);
  } finally {
    signInBusy.value = false;
  }
}

async function pollSignIn(): Promise<void> {
  try {
    const res = await pollScanSignIn();
    if (res.signed_in) {
      stopSignInPoll();
      signInUrl.value = null;
      if (res.connection) connection.value = res.connection;
      else await loadConnection();
      return;
    }
    if (!res.in_progress) {
      stopSignInPoll();
      signInUrl.value = null;
      signInError.value = res.error ?? 'The sign-in did not complete.';
    }
  } catch (err) {
    stopSignInPoll();
    signInError.value = describe(err);
  }
}

export async function abandonSignIn(): Promise<void> {
  stopSignInPoll();
  signInUrl.value = null;
  signInError.value = null;
  try {
    await cancelScanSignIn();
  } catch {
    /* the session times out on its own */
  }
}

export async function signOutSubscription(): Promise<void> {
  connectionBusy.value = true;
  try {
    const res = await signOutScanSubscription();
    connection.value = res.connection;
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 6000 });
  } finally {
    connectionBusy.value = false;
  }
}

/**
 * Start a scan and return its id. Throws the server's refusal unchanged —
 * its sentence, and its `code` for `errorCode` — so the start card can say
 * it beside the button that was pressed (#1008).
 */
export async function beginScan(body: CreateScanBody): Promise<string> {
  const res = await createScan(body);
  await loadScans(true);
  return res.scan_id;
}

/** Start a scan. Returns its id, or null with a toast explaining why not. */
export async function startScan(body: CreateScanBody): Promise<string | null> {
  try {
    return await beginScan(body);
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 8000 });
    // The fix for a refused model name is in one place; go there rather
    // than leave the user to find it from the toast (#886).
    if (errorCode(err) === 'model_invalid') openModelSettings();
    return null;
  }
}

/**
 * The line to paste and the sentence before it, when the server refused a
 * start because the app turns the scanner away (#1019). Null for any other
 * refusal, and for an older server that sent no `fix`.
 */
export function hostRefusal(err: unknown): HostRefusal | null {
  if (errorCode(err) !== 'host_refused') return null;
  const body = (err as ApiError).body as Partial<HostRefusal>;
  if (typeof body.fix !== 'string' || !body.fix) return null;
  return {
    summary: typeof body.summary === 'string' ? body.summary : '',
    fix: body.fix,
    framework: typeof body.framework === 'string' ? body.framework : '',
    settings_file: typeof body.settings_file === 'string' ? body.settings_file : '',
  };
}

/** The server's stable error code, when it sent one. Never the message. */
export function errorCode(err: unknown): string {
  const body = err instanceof ApiError ? err.body : null;
  return body && typeof body === 'object' && typeof (body as { code?: unknown }).code === 'string'
    ? (body as { code: string }).code
    : '';
}

export async function stop(id: string): Promise<void> {
  try {
    await stopScan(id);
    await Promise.all([loadScans(true), loadScan(id, true)]);
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 6000 });
  }
}

/**
 * Start the same scan again and open it.
 *
 * Goes through `startScan`, so a refusal — the app has stopped since, the
 * model is still not connected — arrives as a toast carrying the server's
 * own sentence, and the page stays where it is.
 */
export async function rerun(scan: ScanSummary): Promise<void> {
  const id = await startScan(retryBody(scan));
  if (id) navigate(`/security/${id}`);
}

/** Whether the model settings panel on /security is open. A signal so a
 *  failed scan's "Model settings" button can open it from another page. */
export const modelSettingsOpen = signal(false);
/** One-shot: scroll the panel into view after arriving from that button,
 *  and only then — not every time someone opens it by hand. */
export const revealModelSettings = signal(false);

export function openModelSettings(): void {
  modelSettingsOpen.value = true;
  revealModelSettings.value = true;
  navigate('/security');
}

export async function remove(id: string): Promise<void> {
  try {
    await deleteScan(id);
    if (openScan.value?.id === id) openScan.value = null;
    await loadScans(true);
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 6000 });
  }
}

export async function dismissFinding(
  scanId: string,
  findingId: string,
  disposition: 'open' | 'dismissed',
): Promise<void> {
  try {
    const res = await setFindingDisposition(scanId, findingId, disposition);
    if (openScan.value?.id === scanId) {
      openScan.value = { ...openScan.value, dispositions: res.dispositions };
    }
  } catch (err) {
    pushToast(describe(err), { kind: 'danger', ttl: 6000 });
  }
}

/** Any scan still working — what makes the safety poll worth running. */
export function hasLiveScan(): boolean {
  return scans.value.some(isLiveScan);
}

// ---- live updates ---------------------------------------------------------

let unsubscribe: (() => void) | null = null;
let pollTimer: number | null = null;
let subscribers = 0;

function onEvent(ev: DashboardEvent): void {
  if (!ev.type.startsWith('scan.')) return;
  const id = typeof ev.data.id === 'string' ? ev.data.id : '';
  // A status change reorders and relabels the list; a finding or a cost tick
  // only matters for the scan being looked at.
  if (ev.type === 'scan.status' || ev.type === 'scan.done') {
    void loadScans(true);
  }
  if (id && openScan.value?.id === id) void loadScan(id, true);
}

function tick(): void {
  // Refresh the list unconditionally. Gating this on `hasLiveScan()` made the
  // fallback unable to do the one job it exists for: with the stream down, a
  // scan started from the mobile app or the HTTP API is not in `scans.value`
  // yet, so the gate read false forever and the tab stayed stale until a
  // manual reload. A list read every 15s is the cost of that being correct.
  void loadScans(true);
  const current = openScan.value;
  if (current && isLiveScan(current)) void loadScan(current.id, true);
  // The first-use install takes minutes and nothing else re-reads its
  // state, so the page would say "setting up" until a reload.
  if (connection.value?.install?.state === 'installing') void loadConnection();
}

/**
 * Start receiving updates. Reference-counted, so the route and a detail view
 * can both ask without either one tearing the other's stream down.
 *
 * The poll interval is deliberately slack: events are the real mechanism and
 * this only exists for when the stream is down, so a frequent poll would spend
 * requests to duplicate work already being done.
 */
export function watchScans(): () => void {
  subscribers += 1;
  if (subscribers === 1) {
    unsubscribe = subscribeEvents(onEvent);
    pollTimer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      tick();
    }, 15000);
  }
  return () => {
    subscribers = Math.max(0, subscribers - 1);
    if (subscribers > 0) return;
    unsubscribe?.();
    unsubscribe = null;
    if (pollTimer !== null) window.clearInterval(pollTimer);
    pollTimer = null;
  };
}

/** Test seam: drop every subscription and reset counters. */
export function _resetScanWatchForTest(): void {
  stopSignInPoll();
  subscribers = 0;
  unsubscribe?.();
  unsubscribe = null;
  if (pollTimer !== null) window.clearInterval(pollTimer);
  pollTimer = null;
}
