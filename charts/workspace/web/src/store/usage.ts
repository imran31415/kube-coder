import { signal } from '@preact/signals';
import { getUsageLimits, type UsageLimits } from '../api/usage';

/**
 * The Usage page's data (#1164). Kept outside the page so leaving and coming
 * back shows the last answer at once.
 *
 * Polls are cheap for the server (it answers from a 5-minute cache), and most
 * of them change nothing. Writing an unchanged answer to the signal would
 * still re-render every card and, while idle, keep old closures alive until
 * the next render (#833), so an answer that matches the last one is dropped.
 * The top-level `checked_at` and `refresh_in` differ on every call and say
 * nothing about the cards, so they are left out of the comparison.
 */

export const usageLimits = signal<UsageLimits | null>(null);
/** Set when the page could not be loaded at all. */
export const usageError = signal<string | null>(null);
/** Epoch ms before which Refresh would re-read nothing. */
export const refreshBlockedUntil = signal(0);

let lastKey = '';
let latest = 0;

function keyOf(data: UsageLimits): string {
  return JSON.stringify([data.providers, data.spend_days]);
}

/** Rejects on failure so a polling caller backs off; the message to show is
 *  already in `usageError` by then. */
export async function loadUsage(refresh = false): Promise<void> {
  const mine = ++latest;
  try {
    const next = await getUsageLimits(refresh);
    if (mine !== latest) return;
    const key = keyOf(next);
    if (key !== lastKey) {
      lastKey = key;
      usageLimits.value = next;
    }
    if (usageError.value !== null) usageError.value = null;
    if (refresh) refreshBlockedUntil.value = Date.now() + Math.max(0, next.refresh_in) * 1000;
  } catch (e) {
    if (mine === latest) {
      const msg = 'Could not load usage. Check the connection and try again.';
      if (usageError.value !== msg) usageError.value = msg;
    }
    throw e;
  }
}

/** For tests: forget everything. */
export function resetUsageStore(): void {
  usageLimits.value = null;
  usageError.value = null;
  refreshBlockedUntil.value = 0;
  lastKey = '';
  latest = 0;
}
