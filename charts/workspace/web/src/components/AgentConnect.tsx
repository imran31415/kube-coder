import { useEffect, useRef, useState } from 'preact/hooks';
import type { AgentConnectPoll, AgentConnectStart, SubscriptionsView } from '../api/subscriptions';
import { Button } from './primitives/Button';
import { Input } from './primitives/Input';
import { Icon } from './Icon';
import { pushToast } from '../store/ui';
// Same visual language as the GitHub connect flow — shared ghc-* classes.
import './GithubConnect.css';

type Phase = 'idle' | 'starting' | 'awaiting' | 'verifying' | 'done' | 'error';

const POLL_MS = 1500;
// The CLI exchanges the code within a few seconds; if nothing resolves in a
// minute the session is stuck and the user should start over.
const VERIFY_TIMEOUT_MS = 60_000;

/** The four server calls behind a paste-code sign-in. Called lazily, so a test
 *  that mocks only one agent's calls can still render the other's wrapper. */
export interface AgentConnectApi {
  start: () => Promise<AgentConnectStart>;
  submit: (code: string) => Promise<unknown>;
  poll: () => Promise<AgentConnectPoll>;
  cancel: () => Promise<unknown>;
}

/** Every user-visible string of the flow, so each agent reads as its own. */
export interface AgentConnectCopy {
  connect: string;
  reconnect: string;
  hint: string;
  lead: string;
  open: string;
  codePlaceholder: string;
  confirming: string;
  connected: string;
  toast: string;
  startFailed: string;
  notCompleted: string;
}

export interface AgentConnectProps {
  api: AgentConnectApi;
  copy: AgentConnectCopy;
  /** Called after a successful connect with the refreshed subscription view. */
  onConnected?: (subs?: SubscriptionsView) => void;
  /** True when re-authing an expired login — only changes the button label. */
  reconnect?: boolean;
  verifyTimeoutMs?: number;
}

/**
 * Browser-less paste-code sign-in for an agent CLI (Claude, Antigravity).
 *
 * The server drives the CLI's own login in a background session; we open the
 * provider's sign-in page in the user's browser (no callback into the pod),
 * they approve and paste the one-time code here, and the CLI completes the
 * exchange. There is no time limit on the paste itself — only on the
 * exchange after it.
 */
export function AgentConnect({
  api,
  copy,
  onConnected,
  reconnect,
  verifyTimeoutMs = VERIFY_TIMEOUT_MS,
}: AgentConnectProps) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [url, setUrl] = useState('');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  const phaseRef = useRef<Phase>('idle');
  phaseRef.current = phase;

  function stopPolling() {
    if (timer.current) {
      clearInterval(timer.current);
      timer.current = null;
    }
  }

  // Stop polling + abort the server session if we unmount mid-flow.
  useEffect(() => () => {
    stopPolling();
    if (phaseRef.current === 'starting' || phaseRef.current === 'awaiting'
      || phaseRef.current === 'verifying') {
      void api.cancel().catch(() => {});
    }
  }, []);

  async function begin() {
    setError('');
    setCode('');
    setPhase('starting');
    try {
      const s = await api.start();
      setUrl(s.url);
      setPhase('awaiting');
    } catch (err) {
      setError(err instanceof Error ? err.message : copy.startFailed);
      setPhase('error');
    }
  }

  async function submit() {
    const trimmed = code.trim();
    if (!trimmed) return;
    setError('');
    setPhase('verifying');
    try {
      await api.submit(trimmed);
    } catch (err) {
      // Bad paste (validation) — stay on the code step so they can retry.
      setError(err instanceof Error ? err.message : 'Could not submit the code');
      setPhase('awaiting');
      return;
    }
    startPolling();
  }

  function startPolling() {
    stopPolling();
    const deadline = Date.now() + verifyTimeoutMs;
    timer.current = setInterval(async () => {
      try {
        const r = await api.poll();
        if (r.connected) {
          stopPolling();
          setPhase('done');
          pushToast(copy.toast, { kind: 'success' });
          onConnected?.(r.subscriptions);
        } else if (!r.in_progress) {
          stopPolling();
          setError(r.error || copy.notCompleted);
          setPhase('error');
        } else if (Date.now() > deadline) {
          stopPolling();
          void api.cancel().catch(() => {});
          setError('Timed out waiting for the sign-in to complete. Please try again.');
          setPhase('error');
        }
      } catch {
        // transient — keep polling
      }
    }, POLL_MS);
  }

  function reset() {
    stopPolling();
    void api.cancel().catch(() => {});
    setPhase('idle');
    setUrl('');
    setCode('');
    setError('');
  }

  if (phase === 'done') {
    return (
      <div class="ghc ghc-compact">
        <p class="ghc-connected">
          <Icon name="check" size={14} /> {copy.connected}
        </p>
      </div>
    );
  }

  if (phase === 'awaiting' || phase === 'verifying') {
    return (
      <div class="ghc ghc-compact">
        <p class="ghc-lead">{copy.lead}</p>
        <div class="ghc-actions">
          <a class="btn btn-primary btn-md" href={url} target="_blank" rel="noopener noreferrer">
            <Icon name="link" size={14} /> {copy.open}
          </a>
        </div>
        <div class="ghc-code-row">
          <Input
            value={code}
            placeholder={copy.codePlaceholder}
            aria-label={copy.codePlaceholder}
            disabled={phase === 'verifying'}
            onInput={(e) => setCode((e.target as HTMLInputElement).value)}
            onKeyDown={(e) => { if (e.key === 'Enter') void submit(); }}
          />
          <Button
            variant="primary"
            disabled={phase === 'verifying' || !code.trim()}
            onClick={() => void submit()}
          >
            {phase === 'verifying' ? 'Connecting…' : 'Connect'}
          </Button>
          <Button variant="ghost" disabled={phase === 'verifying'} onClick={reset}>Cancel</Button>
        </div>
        {error && <p class="ghc-error">{error}</p>}
        {phase === 'verifying' && (
          <p class="ghc-waiting muted">
            <span class="ghc-spinner" aria-hidden /> {copy.confirming}
          </p>
        )}
      </div>
    );
  }

  return (
    <div class="ghc ghc-compact">
      {phase === 'error' && error && <p class="ghc-error">{error}</p>}
      <Button variant="primary" onClick={begin} disabled={phase === 'starting'}>
        {phase === 'starting' ? 'Starting…'
          : phase === 'error' ? 'Try again'
            : reconnect ? copy.reconnect : copy.connect}
      </Button>
      {phase !== 'error' && <p class="ghc-hint muted">{copy.hint}</p>}
    </div>
  );
}
