import { checkSession } from './client';
import { eventStreamState, reconnectEventStream, setEventStreamGaveUpHandler } from './events';

/**
 * Bring an idle tab back to life (issue #1141).
 *
 * After a laptop sleep, a frozen tab or a trip through the back/forward cache,
 * open connections are dead even when EventSource still reports OPEN, and an
 * oauth2-proxy session may have ended while nobody was looking. So when the
 * tab comes back we:
 *   1. re-check the session (checkSession() sends the tab to sign-in if it
 *      expired), then
 *   2. open a fresh event stream, skipping any backoff wait.
 *
 * "Comes back" means any of:
 *   - `visibilitychange` to visible after being hidden for RESUME_AFTER_MS, or
 *     at any time while the stream is down;
 *   - `online`;
 *   - `pageshow` with `persisted` (restored from the bfcache);
 *   - a timer that fires far later than scheduled, which is what a system
 *     sleep looks like from a tab that stayed visible.
 * The event stream's own "closed for good" hook also re-checks the session,
 * since an expired sign-in shows up there first.
 */

/** Hidden for at least this long counts as "was away". */
export const RESUME_AFTER_MS = 30_000;
const SLEEP_TICK_MS = 10_000;
/** A tick this late means the machine slept (or the tab was frozen). */
const SLEEP_GAP_MS = 40_000;

let resuming: Promise<void> | null = null;

/** Re-check the session, then reopen the event stream. */
export function resumeAfterIdle(): Promise<void> {
  if (resuming) return resuming;
  resuming = checkSession()
    .then((state) => {
      // An expired session is already on its way to sign-in; opening a
      // stream would only earn another redirect.
      if (state !== 'expired') reconnectEventStream();
    })
    .finally(() => {
      resuming = null;
    });
  return resuming;
}

/**
 * Install the listeners. Idempotent; returns a function that removes them
 * (used by tests).
 */
let uninstall: (() => void) | null = null;
export function installResumeHandlers(): () => void {
  if (uninstall) return uninstall;
  if (typeof window === 'undefined' || typeof document === 'undefined') return () => {};

  let hiddenAt: number | null = document.visibilityState === 'hidden' ? Date.now() : null;

  const onVisibility = () => {
    if (document.visibilityState === 'hidden') {
      hiddenAt = Date.now();
      return;
    }
    const away = hiddenAt !== null && Date.now() - hiddenAt >= RESUME_AFTER_MS;
    hiddenAt = null;
    const down = eventStreamState.value === 'reconnecting' || eventStreamState.value === 'connecting';
    if (away || down) void resumeAfterIdle();
  };
  const onOnline = () => void resumeAfterIdle();
  const onPageShow = (e: PageTransitionEvent) => {
    if (e.persisted) void resumeAfterIdle();
  };

  let lastTick = Date.now();
  const sleepTimer = setInterval(() => {
    const now = Date.now();
    const gap = now - lastTick;
    lastTick = now;
    if (gap >= SLEEP_GAP_MS && document.visibilityState !== 'hidden') void resumeAfterIdle();
  }, SLEEP_TICK_MS);

  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('online', onOnline);
  window.addEventListener('pageshow', onPageShow as EventListener);
  setEventStreamGaveUpHandler(() => void checkSession());

  uninstall = () => {
    document.removeEventListener('visibilitychange', onVisibility);
    window.removeEventListener('online', onOnline);
    window.removeEventListener('pageshow', onPageShow as EventListener);
    clearInterval(sleepTimer);
    setEventStreamGaveUpHandler(null);
    uninstall = null;
  };
  return uninstall;
}
