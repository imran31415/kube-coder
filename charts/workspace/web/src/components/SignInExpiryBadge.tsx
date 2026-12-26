import { useEffect, useState } from 'preact/hooks';
import { getSubscriptions, type SubscriptionsView } from '../api/subscriptions';
import { Icon } from './Icon';
import { Modal } from './Modal';
import { ClaudeCredentialSetup } from './ClaudeCredentialSetup';
import { markSignedIn } from '../store/providerAuth';
import './ProviderAuthCard.css';

const SOON_MS = 3 * 24 * 3600 * 1000;
const POLL_MS = 10 * 60 * 1000;

export interface ExpiryNotice {
  expired: boolean;
  /** "expired", "expires today", "expires in 2 days". */
  when: string;
}

/**
 * The Claude sign-in is about to stop working (#1142): fix it before a run
 * fails. Only a login Claude Code cannot renew by itself counts (`refreshable`
 * false): an expired access token it can refresh is routine, and a badge for
 * it would be a false alarm. A pasted API key overriding the login, or an
 * older server that does not say, shows nothing.
 */
export function expiryNotice(subs: SubscriptionsView | null | undefined, nowMs = Date.now()): ExpiryNotice | null {
  const c = subs?.claude;
  if (!c?.logged_in || c.refreshable !== false || c.overridden_by_key) return null;
  if (c.expired) return { expired: true, when: 'expired' };
  if (typeof c.expires_at !== 'number' || c.expires_at - nowMs > SOON_MS) return null;
  const days = Math.floor((c.expires_at - nowMs) / (24 * 3600 * 1000));
  return { expired: false, when: days < 1 ? 'expires today' : `expires in ${days} day${days === 1 ? '' : 's'}` };
}

/** Topbar pill; opens the Claude sign-in in place. */
export function SignInExpiryBadge() {
  const [notice, setNotice] = useState<ExpiryNotice | null>(null);
  const [open, setOpen] = useState(false);

  async function refresh() {
    try {
      setNotice(expiryNotice((await getSubscriptions()).subscriptions));
    } catch {
      // Status unavailable: say nothing rather than alarm.
    }
  }
  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, []);

  if (!notice) return null;
  return (
    <>
      <button
        type="button"
        class="pac-badge"
        style={{ cursor: 'pointer', fontFamily: 'inherit' }}
        title="Reconnect Claude before your runs start failing"
        onClick={() => setOpen(true)}
      >
        <Icon name="unlink" size={11} /> Claude sign-in {notice.when}
      </button>
      {open && (
        <Modal open onClose={() => setOpen(false)} label="Reconnect Claude" width={520}>
          <div class="pac-dialog">
            <h2 class="pac-dialog-title">Claude sign-in {notice.when}</h2>
            <ClaudeCredentialSetup
              ready={false}
              onConnected={() => {
                markSignedIn({ provider: 'claude', connect: 'claude', key_var: 'ANTHROPIC_API_KEY' });
                setOpen(false);
                void refresh();
              }}
            />
          </div>
        </Modal>
      )}
    </>
  );
}
