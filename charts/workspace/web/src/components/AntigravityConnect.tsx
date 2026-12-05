import {
  startAntigravityConnect,
  submitAntigravityConnectCode,
  pollAntigravityConnect,
  cancelAntigravityConnect,
  type SubscriptionsView,
} from '../api/subscriptions';
import { AgentConnect, type AgentConnectApi, type AgentConnectCopy } from './AgentConnect';

const API: AgentConnectApi = {
  start: () => startAntigravityConnect(),
  submit: (code) => submitAntigravityConnectCode(code),
  poll: () => pollAntigravityConnect(),
  cancel: () => cancelAntigravityConnect(),
};

const COPY: AgentConnectCopy = {
  connect: 'Sign in with Google',
  reconnect: 'Sign in with Google again',
  hint: 'Sign in to Antigravity with your Google account in your browser. No terminal needed.',
  lead: '1. Open the Google sign-in page and approve, then 2. paste the code it shows (or the full URL of that page).',
  open: 'Open Google to sign in',
  codePlaceholder: 'Paste code or URL',
  confirming: 'Confirming with Google…',
  connected: 'Google account connected. Antigravity now uses your sign-in.',
  toast: 'Google account connected',
  startFailed: 'Could not start Google sign-in',
  notCompleted: 'Google sign-in did not complete. Please try again.',
};

/** Browser-less Google sign-in for Antigravity (`agy`) (#958). */
export function AntigravityConnect({
  onConnected,
}: {
  onConnected?: (subs?: SubscriptionsView) => void;
}) {
  return <AgentConnect api={API} copy={COPY} onConnected={onConnected} verifyTimeoutMs={90_000} />;
}
