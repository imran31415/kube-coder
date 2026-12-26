import { useEffect, useRef, useState } from 'preact/hooks';
import { Button } from './primitives/Button';
import { Icon } from './Icon';
import { useSignInDialog } from './useSignInDialog';
import { terminalUrl } from '../api/tasks';
import { routeHref } from '../store/router';
import { pushToast } from '../store/ui';
import { isResolved, markSignedIn, signedInAt, watchProvider } from '../store/providerAuth';
import {
  authBadgeLabel,
  authHeadline,
  providerSettingsHref,
  signInLabel,
  type ProviderAuth,
} from '../util/providerAuth';
import './ProviderAuthCard.css';

export interface ProviderAuthCardProps {
  auth: ProviderAuth;
  /** Re-run the refused work: re-send the chat prompt, continue the Build.
   *  Absent where there is nothing to retry (read-only view). */
  onRetry?: () => void | Promise<void>;
  /** e.g. "Retry message", "Continue build". */
  retryLabel?: string;
}

async function copy(text: string) {
  try {
    if (!navigator.clipboard) throw new Error('no clipboard');
    await navigator.clipboard.writeText(text);
    pushToast('Command copied', { kind: 'success' });
  } catch {
    pushToast('Could not copy. Select the command and copy it by hand.', { kind: 'warn' });
  }
}

/**
 * "This assistant isn't signed in" (#1142), with the fix one tap away.
 *
 * The same card in a chat turn, at the top of a Build and in the mobile web
 * view. It names the provider and why, and opens that provider's own fix in
 * place: Claude and Antigravity sign in in a dialog, a key provider gets its
 * key field (focused), a terminal-only one gets the exact command to copy and
 * a terminal to run it in, and an admin-only one says so.
 *
 * Once the provider is signed in (here, in another card, in Settings or in
 * the terminal; see store/providerAuth) the card becomes Retry. It never
 * retries on its own unless the user ticked the box.
 */
export function ProviderAuthCard({ auth, onRetry, retryLabel = 'Retry' }: ProviderAuthCardProps) {
  const resolved = isResolved(auth, signedInAt.value);
  const [dialog, setDialog] = useState<null | 'connect' | 'key'>(null);
  const Dialog = useSignInDialog(!!dialog);
  const [auto, setAuto] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const autoFired = useRef(false);

  useEffect(() => (resolved ? undefined : watchProvider(auth)), [auth.provider, auth.at, resolved]);

  async function retry() {
    if (!onRetry || busy) return;
    setBusy(true);
    try {
      await onRetry();
      setDone(true);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (resolved && auto && onRetry && !autoFired.current) {
      autoFired.current = true;
      void retry();
    }
  }, [resolved, auto]);

  // Record the credential the dialog actually supplied, so a Claude
  // subscription does not clear a card that needs the Anthropic key.
  function connected(via: 'connect' | 'key') {
    markSignedIn(auth, via);
    setDialog(null);
  }

  const primary = () => {
    if (auth.connect) setDialog('connect');
    else if (auth.key_var) setDialog('key');
    else if (auth.fixable_in === 'terminal') window.open(terminalUrl(), '_blank', 'noopener');
    else window.open(routeHref(providerSettingsHref(auth)), '_blank', 'noopener');
  };

  if (resolved) {
    return (
      <div class="pac pac-ok" role="status" data-provider={auth.provider}>
        <div class="pac-head">
          <Icon name="check" size={14} />
          <span class="pac-title">{auth.label} is signed in.</span>
        </div>
        {onRetry && !done && (
          <div class="pac-actions">
            <Button variant="primary" size="sm" disabled={busy} onClick={() => void retry()}>
              <Icon name="play" size={13} /> {busy ? 'Retrying…' : retryLabel}
            </Button>
          </div>
        )}
        {done && <p class="pac-note muted">Sent. The work continues above.</p>}
      </div>
    );
  }

  const admin = auth.fixable_in === 'admin';
  return (
    <div class="pac" role="alert" data-provider={auth.provider}>
      <div class="pac-head">
        <Icon name="unlink" size={14} />
        <span class="pac-title">{authHeadline(auth)}</span>
      </div>
      {auth.help && <p class="pac-help">{auth.help}</p>}

      {auth.command && !auth.connect && (
        <div class="pac-cmd">
          <code>{auth.command}</code>
          <Button size="sm" variant="ghost" onClick={() => void copy(auth.command!)} aria-label="Copy command">
            <Icon name="copy" size={12} /> Copy
          </Button>
        </div>
      )}

      {admin ? (
        <p class="pac-note">Only the workspace administrator can fix this provider's configuration.</p>
      ) : (
        <div class="pac-actions">
          <Button variant="primary" size="sm" onClick={primary}>
            {auth.fixable_in === 'terminal' && !auth.key_var && <Icon name="terminal" size={13} />}
            {signInLabel(auth)}
          </Button>
          {auth.connect && auth.key_var && (
            <Button size="sm" onClick={() => setDialog('key')}>Use an API key instead</Button>
          )}
          {auth.command && auth.key_var && !auth.connect && (
            <Button size="sm" onClick={() => window.open(terminalUrl(), '_blank', 'noopener')}>
              <Icon name="terminal" size={13} /> Open terminal
            </Button>
          )}
        </div>
      )}

      <div class="pac-foot">
        {onRetry && (
          <label class="pac-auto">
            <input type="checkbox" checked={auto} onChange={(e) => setAuto((e.target as HTMLInputElement).checked)} />
            Retry automatically after I sign in
          </label>
        )}
        <button type="button" class="pac-link" onClick={() => markSignedIn(auth)}>I've signed in</button>
        <a class="pac-link" href={routeHref(providerSettingsHref(auth))} target="_blank" rel="noopener noreferrer">
          Provider settings
        </a>
      </div>

      {dialog && Dialog && (
        <Dialog auth={auth} mode={dialog} onClose={() => setDialog(null)} onConnected={connected} />
      )}
    </div>
  );
}

/** The task-row / board-card form: one pill per affected Build. It turns
 *  green with the same one sign-in that clears every card. */
export function ProviderAuthBadge({ auth }: { auth: ProviderAuth }) {
  const resolved = isResolved(auth, signedInAt.value);
  return (
    <span
      class={`pac-badge${resolved ? ' pac-badge-ok' : ''}`}
      title={resolved ? `${auth.label} is signed in. Open the Build to retry.` : authHeadline(auth)}
      data-provider={auth.provider}
    >
      <Icon name={resolved ? 'check' : 'unlink'} size={11} />
      {resolved ? 'Signed in · retry' : authBadgeLabel(auth)}
    </span>
  );
}
