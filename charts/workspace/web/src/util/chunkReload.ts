import type { ComponentType } from 'preact';
import { lazy } from 'preact/compat';

/**
 * Recover from a stale build (issue #1141).
 *
 * Routes are code-split into hashed chunks. When the dashboard is rebuilt or
 * redeployed while a tab sits idle, the chunk files the old page refers to are
 * gone, so the next visit to a route the tab has not loaded yet fails its
 * dynamic import. preact/compat's `lazy` caches that rejection, so the route
 * stays blank however often the user clicks back to it. Only a full reload,
 * which fetches the new index.html and its new chunk names, fixes it.
 *
 * So a failed chunk load reloads the page once. A loop guard (like
 * client.ts's redirectToSignIn) stops a chunk that is really broken from
 * reloading forever: a second failure within RELOAD_GUARD_MS of the last
 * reload is left to the route's error boundary, which offers a Reload button.
 */

export const RELOAD_GUARD_KEY = 'kc.staleChunkReloadAt';
export const RELOAD_GUARD_MS = 60_000;

let reloadPending = false;

/**
 * A route's code failed to load (lazyRoute's import rejected). Its own class
 * so RouteErrorBoundary can take exactly these and let every other error
 * propagate as it did before the boundary existed.
 */
export class ChunkLoadError extends Error {
  constructor(cause: unknown) {
    super(cause instanceof Error ? cause.message : String(cause));
    this.name = 'ChunkLoadError';
    (this as { cause?: unknown }).cause = cause;
  }
}

/** True when the browser says it has no network. */
export function isOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

function doReload(): void {
  window.location.reload();
}
// Indirection so tests can observe the reload; happy-dom's location.reload
// cannot be spied on.
let reloadImpl: () => void = doReload;
export function _setReloadForTest(fn: (() => void) | null): void {
  reloadImpl = fn ?? doReload;
  reloadPending = false;
}

/**
 * Reload the current URL once to pick up a new build. Returns true when a
 * reload is under way (started now or by an earlier call), false when the
 * loop guard refused because this tab reloaded for the same reason moments
 * ago, or the guard cannot be recorded.
 */
export function reloadForStaleChunk(): boolean {
  if (reloadPending) return true;
  if (typeof window === 'undefined') return false;
  // Offline (a laptop just woke, the wifi dropped), the chunk failed because
  // of the network, not a redeploy. A reload now would swap the dashboard for
  // the browser's offline error page. Leave it to RouteErrorBoundary, which
  // retries on `online`, and do not spend the loop guard.
  if (isOffline()) return false;
  try {
    const last = Number(sessionStorage.getItem(RELOAD_GUARD_KEY) || 0);
    if (last && Date.now() - last < RELOAD_GUARD_MS) return false;
    sessionStorage.setItem(RELOAD_GUARD_KEY, String(Date.now()));
  } catch {
    // No sessionStorage, so no loop guard: do not risk a reload loop.
    return false;
  }
  reloadPending = true;
  reloadImpl();
  return true;
}

/**
 * `lazy()` for a route: when the chunk fails to load, reload the page once
 * and keep the Suspense fallback up meanwhile. If the guard refuses (or the
 * browser is offline), a ChunkLoadError reaches RouteErrorBoundary instead of
 * leaving a blank route.
 */
export function lazyRoute<P = Record<string, never>>(
  load: () => Promise<ComponentType<P>>,
): ComponentType<P> {
  return lazy<ComponentType<P>>(() =>
    load().then(
      (component) => ({ default: component }),
      (err: unknown) => {
        if (reloadForStaleChunk()) return new Promise<never>(() => {});
        throw new ChunkLoadError(err);
      },
    ),
  );
}

/**
 * Vite fires `vite:preloadError` on window when a dynamic import or one of its
 * preloaded dependencies fails to load. Start the guarded reload from there,
 * so imports outside lazyRoute (the touch VNC page) recover too. The error is
 * not swallowed: the importer still sees it, and lazyRoute's own handler
 * finds the reload already pending.
 */
let installed = false;
export function installStaleChunkHandler(): void {
  if (installed || typeof window === 'undefined') return;
  installed = true;
  window.addEventListener('vite:preloadError', () => {
    reloadForStaleChunk();
  });
}
