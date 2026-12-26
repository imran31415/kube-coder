import { AntigravityConnect } from './AntigravityConnect';
import { AgentCredentialSetup } from './AgentCredentialSetup';

/**
 * "Connect Antigravity" panel (#958): Google sign-in first, a GEMINI_API_KEY
 * paste as the alternative. Shown by onboarding and the AI CTO gate when
 * Antigravity is the default agent.
 */
export function AntigravityCredentialSetup({
  ready,
  onConnected,
}: {
  ready: boolean | null;
  onConnected?: (via: 'connect' | 'key') => void;
}) {
  return (
    <AgentCredentialSetup
      ready={ready}
      onConnected={onConnected}
      readyText="Antigravity is connected. You're ready to build."
      signInTitle="Sign in with your Google account"
      signIn={<AntigravityConnect onConnected={() => onConnected?.('connect')} />}
      keyVar="GEMINI_API_KEY"
      keyLabel="Gemini API key"
      keyHint={<>Have a <code>GEMINI_API_KEY</code>? Paste it and Antigravity uses the Gemini API instead.</>}
      keyPlaceholder="Paste key…"
    />
  );
}
