import { useEffect, useRef, useState } from 'preact/hooks';
import { Icon, type IconName } from '../../components/Icon';
import { usePoll } from '../../hooks/usePoll';
import { navigate, routeHref } from '../../store/router';
import { getThreadLinked, type LinkedItem } from '../../api/hypervisor';
import {
  POLL_IDLE_MS, POLL_LIVE_MS, fingerprint, groupLinked, liveCount, needsYou,
  rowPath, statusLabel, summaryLine, timeHint,
} from './linkedWork';
import { publishLinkedBuilds, resetLinkedBuildsFor } from './linkedBuilds';
import './linkedWork.css';

/**
 * "Linked work" (#1157): everything this chat started that is still worth
 * knowing about: the Builds it dispatched, the Factory runs it handed off and
 * the watchers it armed. One slim row under the Activity panel says
 * "2 running · 1 waiting · 3 done"; expanded, each item opens with one click.
 *
 * Renders nothing at all until the chat has linked work. Polls the thread's
 * `/linked` endpoint (recorded state only, cheap) while the page is visible,
 * and sets state only when the answer changed, so an idle chat does not queue
 * no-op updates (#833).
 */
export function LinkedWork({ threadId, running }: { threadId: string; running: boolean }) {
  const [items, setItems] = useState<LinkedItem[]>([]);
  const [open, setOpen] = useState(false);
  const [showEarlier, setShowEarlier] = useState(false);
  const [detail, setDetail] = useState<string | null>(null);
  const seen = useRef('');
  // The turn-end reload can race a poll tick; only the newest request may
  // write, so an older answer that lands last is dropped.
  const seq = useRef(0);

  const load = async () => {
    const mine = ++seq.current;
    const res = await getThreadLinked(threadId);
    if (mine !== seq.current) return;
    const next = Array.isArray(res?.items) ? res.items : [];
    const fp = fingerprint(next);
    if (fp === seen.current) return;
    seen.current = fp;
    setItems(next);
    // The transcript's Build chips (#1159) read the same answer.
    publishLinkedBuilds(threadId, next);
  };
  // A newly opened chat's chips never read the last chat's list. The reset
  // happens here, on mount, not in the closing chat's cleanup: a write while
  // the old transcript unmounts would re-render chips being torn down. An
  // answer still in flight when this chat closes is dropped.
  useEffect(() => {
    resetLinkedBuildsFor(threadId);
    return () => { seq.current += 1; };
  }, [threadId]);

  const live = liveCount(items);
  usePoll(load, live > 0 ? POLL_LIVE_MS : POLL_IDLE_MS);
  // A turn ending is when a newly dispatched Build is most likely to appear.
  const firstRun = useRef(true);
  useEffect(() => {
    if (firstRun.current) {
      firstRun.current = false;
      return;
    }
    void load().catch(() => {});
  }, [running]);

  if (items.length === 0) return null;

  const nowSec = Date.now() / 1000;
  const { recent, earlier } = groupLinked(items, nowSec);
  const waitingCount = items.filter(needsYou).length;
  const shown = showEarlier ? [...recent, ...earlier] : recent;

  return (
    <section class="hv-lw" aria-label="Linked work">
      <button
        type="button"
        class="hv-lw-head"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <Icon name="link" size={13} />
        <span class="hv-lw-title">Linked work</span>
        <span class={`hv-lw-summary${waitingCount ? ' hv-lw-summary--waiting' : ''}`}>
          {summaryLine(items)}
        </span>
        <Icon name="chevron-down" size={13} class={`hv-lw-caret${open ? ' hv-lw-caret--open' : ''}`} />
      </button>
      {open && (
        <div class="hv-lw-body">
          <ul class="hv-lw-list">
            {shown.map((it) => (
              <LinkedRow
                key={it.id}
                it={it}
                nowSec={nowSec}
                open={detail === it.id}
                onToggle={() => setDetail((d) => (d === it.id ? null : it.id))}
              />
            ))}
          </ul>
          {earlier.length > 0 && (
            <button
              type="button"
              class="hv-lw-earlier"
              onClick={() => setShowEarlier((v) => !v)}
              aria-expanded={showEarlier}
            >
              {showEarlier ? 'Hide earlier' : `Show ${earlier.length} earlier`}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

const KIND_ICON: Record<LinkedItem['kind'], IconName> = {
  build: 'tasks',
  factory_run: 'board',
  watcher: 'triggers',
};

const KIND_LABEL: Record<LinkedItem['kind'], string> = {
  build: 'Build',
  factory_run: 'Factory run',
  watcher: 'Watcher',
};

function LinkedRow({
  it, nowSec, open, onToggle,
}: {
  it: LinkedItem;
  nowSec: number;
  open: boolean;
  onToggle: () => void;
}) {
  const path = rowPath(it);
  const tone = it.failed ? 'failed' : it.phase;
  const cls = `hv-lw-row hv-lw-row--${it.kind}${needsYou(it) ? ' hv-lw-row--needs' : ''}`;
  const time = timeHint(it, nowSec);
  const body = (
    <>
      <span class={`hv-lw-dot hv-lw-dot--${tone}`} aria-hidden="true" />
      <span class="hv-lw-kind" title={KIND_LABEL[it.kind]}>
        <Icon name={KIND_ICON[it.kind]} size={12} />
      </span>
      <span class="hv-lw-text">
        <span class="hv-lw-name">{it.title}</span>
        <span class="hv-lw-meta">
          {KIND_LABEL[it.kind]}
          {it.kind === 'factory_run' && ` · ${it.board_name}`}
          {' · '}
          <span class={`hv-lw-status hv-lw-status--${tone}`}>{statusLabel(it)}</span>
          {time && ` · ${time}`}
          {it.kind !== 'watcher' && it.watched && ' · watched'}
        </span>
      </span>
    </>
  );
  const pr = it.kind !== 'watcher' ? it.pr : null;

  return (
    <li class={cls}>
      {path ? (
        <a
          class="hv-lw-main"
          href={routeHref(path)}
          title={`Open ${KIND_LABEL[it.kind].toLowerCase()}: ${it.title}`}
          onClick={(e) => {
            // A middle-click or ⌘/Ctrl-click keeps the browser's new tab.
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
            e.preventDefault();
            navigate(path);
          }}
        >
          {body}
        </a>
      ) : (
        <button type="button" class="hv-lw-main" aria-expanded={open} onClick={onToggle}>
          {body}
        </button>
      )}
      {pr && (
        pr.url ? (
          <a class="hv-lw-pr" href={pr.url} target="_blank" rel="noopener noreferrer"
            title={`Pull request ${pr.repo}#${pr.number}`}>
            <Icon name="pulls" size={11} /> {`#${pr.number}`}
          </a>
        ) : (
          <span class="hv-lw-pr"><Icon name="pulls" size={11} /> {`#${pr.number}`}</span>
        )
      )}
      {it.kind === 'watcher' && open && <WatcherDetail it={it} />}
    </li>
  );
}

function WatcherDetail({ it }: { it: Extract<LinkedItem, { kind: 'watcher' }> }) {
  const [missing, setMissing] = useState(false);
  const expires = it.expires_at && it.phase !== 'done'
    ? new Date(it.expires_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : '';
  return (
    <dl class="hv-lw-detail">
      <dt>Watches</dt>
      <dd><code>{it.watcher_kind}</code> {it.target}</dd>
      {it.note && <><dt>Why</dt><dd>{it.note}</dd></>}
      {it.outcome && <><dt>Result</dt><dd>{it.outcome}</dd></>}
      {expires && <><dt>Expires</dt><dd>{expires}</dd></>}
      {it.delivered_turn && (
        <dd class="hv-lw-detail-actions">
          <button type="button" onClick={() => setMissing(!jumpToWatcherTurn(it.watcher_id))}>
            Show the turn it started
          </button>
          {missing && <span>Not on screen. Show earlier messages, then try again.</span>}
        </dd>
      )}
    </dl>
  );
}

/** Scroll the transcript to the notification a watcher posted. The runner's
 *  message names the watcher id (hypervisor_session `_notification_text`).
 *  Returns false when that message is not rendered (windowed out). */
export function jumpToWatcherTurn(watcherId: string): boolean {
  if (typeof document === 'undefined' || !watcherId) return false;
  const needle = `watcher ${watcherId} `;
  const bubbles = document.querySelectorAll<HTMLElement>('.hv-transcript .hv-msg-user .hv-bubble');
  for (const el of Array.from(bubbles)) {
    if ((el.textContent || '').includes(needle)) {
      el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      el.classList.add('hv-bubble--flash');
      setTimeout(() => el.classList.remove('hv-bubble--flash'), 1600);
      return true;
    }
  }
  return false;
}
