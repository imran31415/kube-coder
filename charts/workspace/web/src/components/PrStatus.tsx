import { useCallback, useEffect, useRef, useState } from 'preact/hooks';
import {
  LABEL_TONE,
  getCheckLog,
  getPull,
  pullErrorFrom,
  safeHref,
  type CheckState,
  type Pull,
  type PullCheck,
  type PullError,
} from '../api/pulls';
import { useLoad } from '../hooks/useLoad';
import { usePoll } from '../hooks/usePoll';
import { routeHref } from '../store/router';
import { Icon } from './Icon';
import { Pill } from './primitives/Pill';
import './primitives/Skeleton.css';
import './PrStatus.css';

/**
 * A pull request's live state in one line: a label, the check counts, and a
 * link out. Clicking the line opens the checks.
 *
 * Built so nobody has to open GitHub to learn whether the checks passed. It
 * shows one thing at a time on purpose: the label answers "is this fine?",
 * and the note below it only appears when something is in the way.
 *
 * Never blank: a placeholder while the first read is in flight, the last good
 * read (marked "not updated") when GitHub stops answering, and one short
 * line with one button when there is nothing to show at all.
 */

const POLL_MS = 15_000;

/** How many checks show before "Show more". A matrix build can fail dozens
 *  at once, and whatever sits under the list has to stay in reach. */
const FIRST_CHECKS = 10;

const MARK: Record<CheckState, string> = {
  passed: '✓',
  failed: '✕',
  running: '●',
  skipped: '○',
};

export const SETTINGS_GITHUB = '/settings/account#github';

export interface PrStatusProps {
  /** `owner/name`. */
  repo: string;
  number: number;
  /** Known before the first read, so the link out works while loading. */
  url?: string;
  /** Called with every successful read, for a parent that gates on it. */
  onPull?: (pull: Pull) => void;
  /** Called when a read fails, so a parent can stop waiting for `onPull`. */
  onError?: (error: PullError) => void;
  /** Change it to read again at once, after something on the page changed
   *  the pull request. What is on screen stays until the answer arrives. */
  reloadKey?: number;
  /** False where the page's own title already carries the number. */
  numbered?: boolean;
  /** Start with the checks showing when one failed or is still running. When
   *  they all passed, the count in the line says everything. */
  defaultOpen?: boolean;
}

/** Keyed on the pull request, so switching to another one starts clean
 *  rather than showing the previous one's checks for a poll interval. */
export function PrStatus(props: PrStatusProps) {
  return <Strip key={`${props.repo}#${props.number}`} {...props} />;
}

function Strip({
  repo,
  number,
  url,
  onPull,
  onError,
  reloadKey = 0,
  numbered = true,
  defaultOpen = false,
}: PrStatusProps) {
  const [pull, setPull] = useState<Pull | null>(null);
  const [error, setError] = useState<PullError | null>(null);
  // null until the user opens or closes the checks: their choice then stays.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const [showAll, setShowAll] = useState(false);
  const alive = useRef(true);
  const tell = useRef({ onPull, onError });
  tell.current = { onPull, onError };

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = useCallback(
    async (fresh = false) => {
      let next: Pull;
      try {
        next = await getPull(repo, number, fresh);
      } catch (e) {
        if (alive.current) {
          const failure = pullErrorFrom(e);
          setError(failure);
          tell.current.onError?.(failure);
        }
        throw e; // lets usePoll back off instead of hammering a broken read
      }
      if (!alive.current) return;
      setPull(next);
      setError(null);
      tell.current.onPull?.(next);
      // An old answer means GitHub is refusing or down: ask less often until
      // it recovers (the server backs off too).
      if (next.stale) throw new Error('pull request read is stale');
    },
    [repo, number],
  );

  // A finished pull request cannot change, and a deleted one will not come
  // back, so both are read once and left alone. Every other failure
  // (permission_denied included: GitHub answers a repository it will not
  // show as if it did not exist) keeps being asked, with usePoll's backoff.
  const settled = pull ? pull.state !== 'open' : error?.code === 'not_found';
  usePoll(() => load(), POLL_MS, { enabled: !settled });

  useEffect(() => {
    if (reloadKey) void load().catch(() => {});
  }, [reloadKey, load]);

  const retry = () => void load(true).catch(() => {});
  const link = safeHref(pull?.url) ?? safeHref(url) ?? undefined;

  if (!pull) {
    return (
      <div class="pr-status" data-testid="pr-status">
        {(numbered || !error || link) && (
          <div class="pr-status-row">
            {numbered && <span class="pr-status-number">PR #{number}</span>}
            {!error && (
              <span
                class="kc-skel-bar pr-status-skel"
                role="status"
                aria-busy="true"
                aria-label="Loading pull request"
              />
            )}
            {link && <OutLink href={link} />}
          </div>
        )}
        {error && <PullErrorLine error={error} link={link} onRetry={retry} />}
      </div>
    );
  }

  const items = pull.checks.items;
  const loud = items.filter((c) => c.state === 'failed' || c.state === 'running');
  const quiet = items.filter((c) => c.state !== 'failed' && c.state !== 'running');
  // Failed and running ones first. The rest wait behind "Show more", unless
  // nothing failed or is running; so does the end of a long list.
  const shown = showAll
    ? [...loud, ...quiet]
    : (loud.length ? loud : quiet).slice(0, FIRST_CHECKS);
  const hidden = items.length - shown.length;
  const open = chosen ?? (defaultOpen && loud.length > 0);

  return (
    <div class="pr-status" data-testid="pr-status">
      <div class="pr-status-row">
        <button
          type="button"
          class="pr-status-head"
          aria-expanded={items.length ? open : undefined}
          disabled={!items.length}
          onClick={() => setChosen(!open)}
        >
          <Pill tone={LABEL_TONE[pull.label]}>{pull.label_text}</Pill>
          {numbered && <span class="pr-status-number">PR #{pull.number}</span>}
          {(pull.summary || items.length > 0) && (
            <span class="pr-status-summary">
              {pull.summary}
              {items.length > 0 && (
                <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14} />
              )}
            </span>
          )}
        </button>
        {link && <OutLink href={link} />}
      </div>

      {pull.note && <p class="pr-status-note">{pull.note}</p>}
      {pull.label === 'checks_unknown' && (
        <p class="pr-status-note">Not every check could be read.</p>
      )}

      {pull.error && (
        <PullErrorLine
          error={pull.error}
          link={link}
          onRetry={retry}
          prefix={pull.stale ? 'Not updated.' : undefined}
        />
      )}

      {open && (
        <ul class="pr-status-checks">
          {shown.map((c) => (
            <CheckRow key={c.name + c.id} check={c} repo={repo} number={number} />
          ))}
          {hidden > 0 && (
            <li>
              <button type="button" class="pr-status-more" onClick={() => setShowAll(true)}>
                Show {hidden} more
              </button>
            </li>
          )}
          {pull.checks.truncated && (
            <li class="pr-status-hint">
              Showing the first {items.length} of {pull.checks.total} checks.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

function CheckRow({
  check,
  repo,
  number,
}: {
  check: PullCheck;
  repo: string;
  number: number;
}) {
  const [logOpen, setLogOpen] = useState(false);
  // Only a failed check that GitHub keeps a log for has a "why".
  const hasLog = check.state === 'failed' && check.id !== '';
  const href = safeHref(check.url);
  return (
    <li class={`pr-check pr-check-${check.state}`}>
      <div class="pr-check-line">
        <span class="pr-check-mark" role="img" aria-label={check.state}>
          {MARK[check.state]}
        </span>
        {href ? (
          <a
            class="pr-check-name"
            href={href}
            target="_blank"
            rel="noreferrer noopener"
          >
            {check.name}
          </a>
        ) : (
          <span class="pr-check-name">{check.name}</span>
        )}
        {hasLog && (
          <button
            type="button"
            class="pr-status-more"
            aria-expanded={logOpen}
            aria-label={`${logOpen ? 'Hide' : 'Show'} log for ${check.name}`}
            onClick={() => setLogOpen((v) => !v)}
          >
            {logOpen ? 'Hide log' : 'Show log'}
          </button>
        )}
      </div>
      {logOpen && <CheckLogView check={check} repo={repo} number={number} />}
    </li>
  );
}

/** Why a check failed: the lines of its log that say so, not the whole log. */
function CheckLogView({
  check,
  repo,
  number,
}: {
  check: PullCheck;
  repo: string;
  number: number;
}) {
  const { data, error, retry } = useLoad(
    (fresh) => getCheckLog(repo, number, check.id, fresh),
    (e) => pullErrorFrom(e, 'this log'),
  );
  if (error) {
    return (
      <PullErrorLine
        error={error}
        link={safeHref(check.url) ?? undefined}
        onRetry={retry}
      />
    );
  }
  if (!data) {
    return (
      <span
        class="kc-skel-bar pr-status-skel"
        role="status"
        aria-busy="true"
        aria-label="Loading log"
      />
    );
  }
  return (
    <div class="pr-check-log">
      {data.step && (
        <p class="pr-status-note">
          Failed at <code>{data.step}</code>
        </p>
      )}
      <pre tabIndex={0} aria-label={`Log for ${check.name}`}>
        {data.excerpt}
      </pre>
    </div>
  );
}

function OutLink({ href }: { href: string }) {
  return (
    <a
      class="pr-status-link"
      href={href}
      target="_blank"
      rel="noreferrer noopener"
    >
      Open on GitHub ↗
    </a>
  );
}

/** One short line and, at most, one thing to press. */
export function PullErrorLine({
  error,
  link,
  onRetry,
  prefix,
}: {
  error: PullError;
  link?: string;
  onRetry: () => void;
  prefix?: string;
}) {
  return (
    <p class="pr-status-error" role="status">
      <span>
        {prefix ? `${prefix} ` : ''}
        {error.message}
      </span>
      {error.action === 'retry' && (
        <button type="button" class="pr-status-action" onClick={onRetry}>
          Retry
        </button>
      )}
      {error.action === 'connect' && (
        <a class="pr-status-action" href={routeHref(SETTINGS_GITHUB)}>
          Connect GitHub
        </a>
      )}
      {error.action === 'open' && link && (
        <a
          class="pr-status-action"
          href={link}
          target="_blank"
          rel="noreferrer noopener"
        >
          Open on GitHub
        </a>
      )}
    </p>
  );
}
