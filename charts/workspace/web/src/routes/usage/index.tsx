import { useEffect, useState } from 'preact/hooks';
import { safeHref } from '../../api/pulls';
import type { UsageBalance, UsageProvider, UsageState, UsageWindow } from '../../api/usage';
import { Button } from '../../components/primitives/Button';
import { EmptyState } from '../../components/primitives/EmptyState';
import { Pill } from '../../components/primitives/Pill';
import { CardListSkeleton } from '../../components/primitives/Skeleton';
import { usePoll } from '../../hooks/usePoll';
import { loadUsage, refreshBlockedUntil, usageError, usageLimits } from '../../store/usage';
import {
  exactTime,
  formatMoney,
  formatPercent,
  isShown,
  lockedLine,
  providerTone,
  resetsIn,
  sortProviders,
  sourceLine,
  spendLine,
  windowTone,
} from './format';
import './usage.css';

/**
 * Usage (#1164): one card per provider account the agents run on, each
 * answering "how much do I have left, and when does it reset?".
 *
 * The numbers are the provider's own wherever it offers them; KubeCoder's
 * own spend sits beside them, labelled as its estimate. The server caches
 * each provider for 5 minutes, so this page polls at that pace, never while
 * the tab is hidden.
 */

const POLL_MS = 5 * 60_000;

const STATE_PILL: Partial<Record<UsageState, { text: string; tone: 'warn' | 'danger' | 'neutral' }>> = {
  stale: { text: 'Needs sign-in', tone: 'warn' },
  error: { text: 'Not available', tone: 'danger' },
  unsupported: { text: 'No usage API', tone: 'neutral' },
  pending: { text: 'Checking…', tone: 'neutral' },
  not_connected: { text: 'Not connected', tone: 'neutral' },
};

/** Re-render every minute so "resets in" stays true without a request. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(id);
  }, []);
  return now;
}

export function UsageRoute() {
  usePoll(() => loadUsage(), POLL_MS);
  const [refreshing, setRefreshing] = useState(false);
  const now = useNow();
  const blocked = refreshBlockedUntil.value > now;

  const refresh = async () => {
    setRefreshing(true);
    try {
      await loadUsage(true);
    } catch {
      /* the error line says so */
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <div class="route usage-route">
      <header class="route-header route-header-with-action">
        <div>
          <h1 class="route-title">Usage</h1>
          <p class="route-subtitle muted">
            How much of each provider's limit is used, and when it resets.
          </p>
        </div>
        <Button
          variant="secondary"
          onClick={refresh}
          disabled={refreshing || blocked}
          title={blocked ? 'Just checked. Refresh again in a minute.' : 'Ask the providers again'}
        >
          {refreshing ? 'Refreshing…' : 'Refresh'}
        </Button>
      </header>
      <UsageBody now={now} onRetry={refresh} />
    </div>
  );
}

function UsageBody({ now, onRetry }: { now: number; onRetry: () => void }) {
  const data = usageLimits.value;
  const failed = usageError.value;

  if (!data) {
    return failed ? (
      <EmptyState title={failed} action={<Button onClick={onRetry}>Retry</Button>} />
    ) : (
      <CardListSkeleton count={3} label="Loading usage" />
    );
  }

  const sorted = sortProviders(data.providers);
  const shown = sorted.filter(isShown);
  const hidden = sorted.filter((p) => !isShown(p));

  return (
    <>
      {failed && <p class="usage-stale-line" role="status">Not updated. {failed}</p>}
      {shown.length === 0 ? (
        <EmptyState
          title="No provider is connected"
          description="Sign in to Claude or Codex, or add a provider key in Settings, to see its limits here."
        />
      ) : (
        <div class="usage-grid">
          {shown.map((p) => (
            <ProviderCard key={p.provider} p={p} now={now} />
          ))}
        </div>
      )}
      {hidden.length > 0 && (
        <details class="usage-unconnected">
          <summary>
            Not connected <span class="usage-count">{hidden.length}</span>
          </summary>
          <ul>
            {hidden.map((p) => (
              <li key={p.provider}>
                <span class="usage-unconnected-name">{p.label}</span>
                <span class="muted">{p.message}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <p class="usage-footnote muted">
        Provider numbers come from each provider's own usage report and are cached for 5
        minutes. KubeCoder spend is KubeCoder's own estimate for Builds and chats it ran.
      </p>
    </>
  );
}

function ProviderCard({ p, now }: { p: UsageProvider; now: number }) {
  const tone = providerTone(p);
  const pill = STATE_PILL[p.state];
  const full = tone === 'danger';
  const source = sourceLine(p, now);
  const consoleHref = safeHref(p.console_url);
  const headingId = `usage-${p.provider}`;

  return (
    <section class={`usage-card usage-tone-${tone}`} aria-labelledby={headingId} data-state={p.state}>
      <header class="usage-card-head">
        <h2 class="usage-card-title" id={headingId}>
          {p.label}
        </h2>
        {p.plan && <span class="usage-plan">{p.plan}</span>}
        {pill && <Pill tone={pill.tone}>{pill.text}</Pill>}
      </header>

      {full && (
        <p class="usage-locked" role="alert">
          {lockedLine(p, now)}
        </p>
      )}

      {p.windows.length > 0 && (
        <ul class="usage-windows">
          {p.windows.map((w, i) => (
            <WindowRow key={`${w.name}-${w.scope}-${i}`} w={w} now={now} />
          ))}
        </ul>
      )}

      {p.balances.length > 0 && (
        <ul class="usage-balances">
          {p.balances.map((b, i) => (
            <BalanceRow key={`${b.label}-${b.currency}-${i}`} b={b} />
          ))}
        </ul>
      )}

      {p.message && <p class="usage-message muted">{p.message}</p>}

      {p.own_spend && (
        <p class="usage-spend">
          <span class="usage-spend-label">KubeCoder spend</span> {spendLine(p.own_spend)}
          <span class="usage-spend-note muted"> · KubeCoder's own estimate</span>
        </p>
      )}

      {(source || consoleHref) && (
        <footer class="usage-card-foot muted">
          {source && <span>{source}</span>}
          {consoleHref && (
            <a href={consoleHref} target="_blank" rel="noopener noreferrer">
              Open {p.provider === 'codex' ? 'ChatGPT' : 'console'}
            </a>
          )}
        </footer>
      )}
    </section>
  );
}

function WindowRow({ w, now }: { w: UsageWindow; now: number }) {
  const tone = windowTone(w);
  const used = w.used_percent;
  const reset = resetsIn(w.resets_at, now);
  const label = w.scope && w.scope !== 'all models' ? `${w.name} · ${w.scope}` : w.name;
  return (
    <li class={`usage-window usage-tone-${tone}`}>
      <div class="usage-window-line">
        <span class="usage-window-name">{label}</span>
        <span class="usage-window-pct">{used == null ? w.note || '—' : `${formatPercent(used)} used`}</span>
      </div>
      <div
        class="usage-bar"
        role="progressbar"
        aria-label={`${label} used`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={used == null ? undefined : Math.min(100, Math.round(used))}
      >
        <div class="usage-bar-fill" style={{ width: `${Math.min(100, Math.max(0, used ?? 0))}%` }} />
      </div>
      {reset && (
        <span class="usage-window-reset muted" title={exactTime(w.resets_at)}>
          {reset}
        </span>
      )}
    </li>
  );
}

function BalanceRow({ b }: { b: UsageBalance }) {
  const amount = formatMoney(b.amount, b.currency);
  const of = b.limit != null ? ` of ${formatMoney(b.limit, b.currency)}` : '';
  return (
    <li class="usage-balance">
      <span class="usage-balance-label">{b.label}</span>
      <span class="usage-balance-amount">
        {amount}
        <span class="muted">{of}</span>
      </span>
    </li>
  );
}
