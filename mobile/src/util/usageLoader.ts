/**
 * The Usage screen's loads (#1164), outside React so the rules are tested:
 *
 * - An answer that changes no card is dropped before it reaches state. The
 *   top-level `checked_at` and `refresh_in` differ on every call and say
 *   nothing about the cards.
 * - The failed flag is only written when it changes. A poll that writes the
 *   same value still queues an update, and while idle that keeps old
 *   closures alive (#833).
 * - Pull to refresh asks the server to re-read only once its throttle
 *   (`refresh_in`) has passed; inside it, it just asks again.
 */
import type { UsageLimits } from '../api/usageTypes';

export interface UsageLoader {
  load(refresh?: boolean): Promise<void>;
  /** Pull to refresh at `now` (epoch ms). */
  refresh(now?: number): Promise<void>;
}

export function createUsageLoader(
  get: (refresh: boolean) => Promise<UsageLimits>,
  { onData, onFailed }: { onData: (data: UsageLimits) => void; onFailed: (failed: boolean) => void },
): UsageLoader {
  let lastKey = '';
  let failed = false;
  let blockedUntil = 0;

  async function ask(refresh: boolean, now: number): Promise<void> {
    try {
      const next = await get(refresh);
      const key = JSON.stringify([next.providers, next.spend_days]);
      if (key !== lastKey) {
        lastKey = key;
        onData(next);
      }
      if (failed) {
        failed = false;
        onFailed(false);
      }
      if (refresh) blockedUntil = now + Math.max(0, next.refresh_in) * 1000;
    } catch {
      if (!failed) {
        failed = true;
        onFailed(true);
      }
    }
  }

  return {
    load: (refresh = false) => ask(refresh, Date.now()),
    refresh: (now = Date.now()) => ask(now >= blockedUntil, now),
  };
}
