import { describe, expect, it } from 'vitest';
import { expiryNotice } from './SignInExpiryBadge';
import type { SubscriptionsView } from '../api/subscriptions';

// #1142 nice-to-have: warn before a Claude login that cannot renew itself
// stops working, and never for the routine expiry of a refreshable token.

const now = 1_800_000_000_000;
const view = (claude: Record<string, unknown>) =>
  ({ claude: { logged_in: true, ...claude }, codex: { logged_in: false } }) as unknown as SubscriptionsView;

describe('expiryNotice', () => {
  it('flags an expired login Claude cannot renew', () => {
    expect(expiryNotice(view({ expired: true, refreshable: false }), now)).toEqual({ expired: true, when: 'expired' });
  });
  it('flags one that expires within three days', () => {
    expect(expiryNotice(view({ expires_at: now + 2.5 * 86400e3, refreshable: false }), now))
      .toEqual({ expired: false, when: 'expires in 2 days' });
    expect(expiryNotice(view({ expires_at: now + 3600e3, refreshable: false }), now)?.when).toBe('expires today');
  });
  it('stays quiet for a refreshable token, a key override, a far expiry or an older server', () => {
    expect(expiryNotice(view({ expired: true, refreshable: true }), now)).toBeNull();
    expect(expiryNotice(view({ expired: true, refreshable: false, overridden_by_key: true }), now)).toBeNull();
    expect(expiryNotice(view({ expires_at: now + 30 * 86400e3, refreshable: false }), now)).toBeNull();
    expect(expiryNotice(view({ expired: true }), now)).toBeNull();
    expect(expiryNotice(null, now)).toBeNull();
  });
});
