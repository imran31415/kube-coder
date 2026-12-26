import { useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { Button } from './primitives/Button';
import { Input } from './primitives/Input';
import { Icon } from './Icon';
import { setProviderKey, type ProviderVar } from '../api/providerKeys';
import { pushToast } from '../store/ui';
import './ClaudeCredentialSetup.css';

export interface AgentCredentialSetupProps {
  /** Tri-state credential presence: true shows the connected confirmation,
   *  false/null shows the two connect options. */
  ready: boolean | null;
  /** Fired after a successful connect via EITHER path, saying which: the
   *  sign-in ('connect') or the API key ('key'). A sign-in card resolves only
   *  the cards that credential fixes (#1142). */
  onConnected?: (via: 'connect' | 'key') => void;
  /** Line shown once connected. */
  readyText: string;
  /** Title of the recommended sign-in option. */
  signInTitle?: string;
  /** The sign-in flow itself (e.g. <ClaudeConnect>). Absent for a provider
   *  that only takes a key: then the key field is all there is (#1142). */
  signIn?: ComponentChildren;
  keyVar: ProviderVar;
  /** e.g. "Anthropic API key" — the input's accessible name and toast subject. */
  keyLabel: string;
  keyHint: ComponentChildren;
  keyPlaceholder: string;
  /** Put the cursor in the key field (a sign-in card opened for the key). */
  autoFocusKey?: boolean;
}

/**
 * The shared "connect your agent" panel (#494, #958): browser sign-in first
 * (recommended — no key to hunt for), a provider-key paste as the secondary
 * path. Reused by onboarding and the AI CTO gate for whichever agent is the
 * workspace default.
 */
export function AgentCredentialSetup({
  ready,
  onConnected,
  readyText,
  signInTitle,
  signIn,
  keyVar,
  keyLabel,
  keyHint,
  keyPlaceholder,
  autoFocusKey,
}: AgentCredentialSetupProps) {
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);

  async function saveKey() {
    const trimmed = key.trim();
    if (!trimmed) return;
    setBusy(true);
    try {
      await setProviderKey(keyVar, trimmed);
      setKey('');
      pushToast(`${keyLabel} saved`, { kind: 'success' });
      onConnected?.('key');
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Save failed', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  if (ready) {
    return (
      <div class="ccs ccs-done">
        <p class="ghc-connected">
          <Icon name="check" size={14} /> {readyText}
        </p>
      </div>
    );
  }

  return (
    <div class="ccs">
      {signIn && (
        <>
          <div class="ccs-option ccs-option-primary">
            <div class="ccs-option-head">
              <span class="ccs-option-title">{signInTitle}</span>
              <span class="ccs-badge">Recommended</span>
            </div>
            {signIn}
          </div>

          <div class="ccs-or" aria-hidden>
            <span>or</span>
          </div>
        </>
      )}

      <div class="ccs-option">
        <div class="ccs-option-head">
          <span class="ccs-option-title">{signIn ? 'Paste an API key' : keyLabel}</span>
        </div>
        <p class="ccs-hint muted">{keyHint}</p>
        <div class="ccs-key-row">
          <Input
            fullWidth
            type="password"
            aria-label={keyLabel}
            value={key}
            placeholder={keyPlaceholder}
            disabled={busy}
            autoFocus={autoFocusKey}
            onInput={(e) => setKey((e.target as HTMLInputElement).value)}
            onKeyDown={(e) => { if (e.key === 'Enter') void saveKey(); }}
          />
          <Button variant="secondary" type="button" disabled={busy || !key.trim()} onClick={() => void saveKey()}>
            <Icon name="check" size={14} /> Save key
          </Button>
        </div>
      </div>
    </div>
  );
}
