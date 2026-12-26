import type { ComponentChildren } from 'preact';
import { Modal } from './Modal';
import { ClaudeCredentialSetup } from './ClaudeCredentialSetup';
import { AntigravityCredentialSetup } from './AntigravityCredentialSetup';
import { AgentCredentialSetup } from './AgentCredentialSetup';
import type { ProviderVar } from '../api/providerKeys';
import type { ProviderAuth } from '../util/providerAuth';

/** The key field's name: the API's vendor where it differs from the agent. */
const KEY_LABELS: Record<string, string> = {
  ANTHROPIC_API_KEY: 'Anthropic API key',
  GEMINI_API_KEY: 'Gemini API key',
};
export const keyLabel = (a: Pick<ProviderAuth, 'key_var' | 'label'>) =>
  KEY_LABELS[a.key_var ?? ''] ?? `${a.label} API key`;

/**
 * The in-place sign-in for a refused provider (#1142): the subscription
 * connect flow for Claude or Antigravity, otherwise its key field.
 *
 * Its own module, loaded the first time a dialog opens: the three setup flows
 * are the heaviest part of the card, and every Build and chat page carries the
 * card while almost none of them ever open it.
 */
export function ProviderSignInDialog({
  auth,
  mode,
  title,
  onClose,
  onConnected,
}: {
  auth: Pick<ProviderAuth, 'label' | 'connect' | 'key_var'>;
  mode: 'connect' | 'key';
  title?: ComponentChildren;
  onClose: () => void;
  onConnected: (via: 'connect' | 'key') => void;
}) {
  return (
    <Modal open onClose={onClose} label={`Sign in to ${auth.label}`} width={520}>
      <div class="pac-dialog">
        <h2 class="pac-dialog-title">{title ?? (mode === 'key' ? keyLabel(auth) : `Sign in to ${auth.label}`)}</h2>
        {mode === 'connect' && auth.connect === 'claude' ? (
          <ClaudeCredentialSetup ready={false} onConnected={onConnected} />
        ) : mode === 'connect' && auth.connect === 'antigravity' ? (
          <AntigravityCredentialSetup ready={false} onConnected={onConnected} />
        ) : (
          <AgentCredentialSetup
            ready={false}
            onConnected={onConnected}
            readyText={`${auth.label} is connected.`}
            keyVar={auth.key_var as ProviderVar}
            keyLabel={keyLabel(auth)}
            keyHint={<>Saved as <code>{auth.key_var}</code> for every agent that uses it. Never shown again.</>}
            keyPlaceholder="Paste key…"
            autoFocusKey
          />
        )}
      </div>
    </Modal>
  );
}

export type ProviderSignInDialogType = typeof ProviderSignInDialog;

