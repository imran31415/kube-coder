import { ClaudeConnect } from './ClaudeConnect';
import { AgentCredentialSetup } from './AgentCredentialSetup';

export interface ClaudeCredentialSetupProps {
  /** Tri-state credential presence from store/claude: true shows the connected
   *  confirmation, false/null shows the two connect options. */
  ready: boolean | null;
  /** Fired after a successful connect via EITHER path (OAuth or API key) so the
   *  parent can re-probe readiness (refreshClaudeReady) and advance. */
  onConnected?: (via: 'connect' | 'key') => void;
}

/**
 * The shared "connect your Claude account" panel (#494). Offers BOTH options,
 * OAuth-first: browser sign-in with a Claude Pro/Max subscription
 * (recommended — no key to hunt for), and an ANTHROPIC_API_KEY paste as the
 * secondary path. Reused by the onboarding Claude step and the AI CTO
 * first-win gate so both surfaces present the same choice.
 */
export function ClaudeCredentialSetup({ ready, onConnected }: ClaudeCredentialSetupProps) {
  return (
    <AgentCredentialSetup
      ready={ready}
      onConnected={onConnected}
      readyText="Claude is connected. You're ready to build."
      signInTitle="Sign in with your Claude account"
      signIn={<ClaudeConnect onConnected={() => onConnected?.('connect')} />}
      keyVar="ANTHROPIC_API_KEY"
      keyLabel="Anthropic API key"
      keyHint={<>Already have an <code>ANTHROPIC_API_KEY</code>? Paste it — billed to your Anthropic API account.</>}
      keyPlaceholder="sk-ant-…"
    />
  );
}
