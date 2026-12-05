import {
  startClaudeConnect,
  submitClaudeConnectCode,
  pollClaudeConnect,
  cancelClaudeConnect,
  type SubscriptionsView,
} from '../api/subscriptions';
import { AgentConnect, type AgentConnectApi, type AgentConnectCopy } from './AgentConnect';

export interface ClaudeConnectProps {
  /** Called after a successful connect with the refreshed subscription view. */
  onConnected?: (subs?: SubscriptionsView) => void;
  /** True when re-authing an expired login — only changes the button label. */
  reconnect?: boolean;
}

const API: AgentConnectApi = {
  start: () => startClaudeConnect(),
  submit: (code) => submitClaudeConnectCode(code),
  poll: () => pollClaudeConnect(),
  cancel: () => cancelClaudeConnect(),
};

const COPY: AgentConnectCopy = {
  connect: 'Connect Claude account',
  reconnect: 'Reconnect Claude account',
  hint: 'Use your Claude Pro/Max subscription — sign in with your browser, no terminal needed.',
  lead: '1. Open the sign-in page and approve, then 2. paste the code Claude shows you.',
  open: 'Open Claude to sign in',
  codePlaceholder: 'Paste authorization code',
  confirming: 'Confirming with Claude…',
  connected: 'Claude account connected. Assistants now use your subscription.',
  toast: 'Claude account connected',
  startFailed: 'Could not start Claude sign-in',
  notCompleted: 'Claude sign-in did not complete. Please try again.',
};

/**
 * Browser-less "Connect Claude account" flow: drives the server-side
 * `claude auth login` OAuth flow so a first-time user never has to open a
 * terminal. Reverse of the GitHub device flow: there the user carries a code
 * TO github.com, here they bring one BACK from claude.ai.
 */
export function ClaudeConnect({ onConnected, reconnect }: ClaudeConnectProps) {
  return <AgentConnect api={API} copy={COPY} onConnected={onConnected} reconnect={reconnect} />;
}
