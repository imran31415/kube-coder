import { useEffect, useRef, useState } from 'preact/hooks';
import { memoryHref, type MemoryTrace, type MemoryVia, type UsedMemory } from '../api/memory';
import { AppLink } from './AppLink';
import './MemoriesUsed.css';

/** The groups people see, in order, in plain words (#955). Search hits are
 *  not a use, so they sit behind one "Show N from searches" toggle. */
const GROUPS: { via: MemoryVia; label: string }[] = [
  { via: 'inject', label: 'Given at start' },
  { via: 'recall', label: 'Looked up' },
  { via: 'write', label: 'Saved' },
  // Rated without being looked up first, e.g. a memory it was given (#956).
  { via: 'feedback', label: 'Rated' },
  { via: 'read', label: 'Used before tracing' },
];

type State =
  | { kind: 'loading' }
  | { kind: 'error' }
  | { kind: 'ready'; trace: MemoryTrace };

/**
 * The memories a Build or chat used, grouped by how. Shared by the Build
 * page (Info tab) and the chat's Activity panel.
 *
 * Without `emptyText` it renders nothing while loading or when nothing was
 * used, so a quiet chat panel stays clean. A failure is one line + Retry.
 */
export function MemoriesUsed({ load, reloadKey, emptyText, title }: {
  load: () => Promise<MemoryTrace>;
  /** Fetch again when this changes (e.g. the Build's status). */
  reloadKey?: unknown;
  /** Shown when nothing was used; omit to render nothing instead. */
  emptyText?: string;
  /** Heading above the list, shown only when there is something to show. */
  title?: string;
}) {
  const [state, setState] = useState<State>({ kind: 'loading' });
  const [showHits, setShowHits] = useState(false);
  // A late answer for an earlier request (or after unmount) is ignored.
  const latest = useRef(0);

  function fetchTrace() {
    const mine = ++latest.current;
    load().then(
      (trace) => { if (mine === latest.current) setState({ kind: 'ready', trace }); },
      () => { if (mine === latest.current) setState({ kind: 'error' }); },
    );
  }

  useEffect(() => {
    fetchTrace();
    return () => { latest.current++; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey]);

  const heading = title ? <div class="mu-title">{title}</div> : null;

  if (state.kind === 'loading') {
    return emptyText ? <p class="mu-note muted">Loading memories…</p> : null;
  }
  if (state.kind === 'error') {
    return (
      <div class="mu">
        {heading}
        <p class="mu-error" role="alert">
          Couldn't load memories.{' '}
          <button
            type="button"
            class="mu-retry"
            onClick={() => { setState({ kind: 'loading' }); fetchTrace(); }}
          >
            Retry
          </button>
        </p>
      </div>
    );
  }

  const { memories } = state.trace;
  const groups = GROUPS
    .map((g) => ({ ...g, items: memories.filter((m) => m.via === g.via) }))
    .filter((g) => g.items.length > 0);
  const hits = memories.filter((m) => m.via === 'search_hit');
  if (groups.length === 0 && hits.length === 0) {
    return emptyText ? <p class="mu-note muted">{emptyText}</p> : null;
  }

  return (
    <div class="mu">
      {heading}
      <dl class="mu-groups">
        {groups.map((g) => (
          <div class="mu-row" key={g.via}>
            <dt class="mu-label">{g.label}</dt>
            <dd class="mu-items"><MemoryList items={g.items} via={g.via} /></dd>
          </div>
        ))}
        {showHits && hits.length > 0 && (
          <div class="mu-row">
            <dt class="mu-label">In searches</dt>
            <dd class="mu-items"><MemoryList items={hits} via="search_hit" /></dd>
          </div>
        )}
      </dl>
      {hits.length > 0 && (
        <button
          type="button"
          class="mu-toggle"
          aria-expanded={showHits}
          onClick={() => setShowHits(!showHits)}
        >
          {showHits ? 'Hide searches' : `Show ${hits.length} from searches`}
        </button>
      )}
    </div>
  );
}

function MemoryList({ items, via }: { items: UsedMemory[]; via: MemoryVia }) {
  return (
    <>
      {items.map((m, i) => {
        const times = m.uses[via] ?? 0;
        const full = `${m.namespace}.${m.key}`;
        return (
          <span class="mu-item" key={full}>
            {i > 0 && <span class="mu-sep" aria-hidden="true"> · </span>}
            {m.deleted ? (
              <span class="mu-deleted" title={full}>{m.key} (deleted)</span>
            ) : (
              <AppLink class="mu-link" path={memoryHref(m.namespace, m.key)} title={full}>
                {m.key}
              </AppLink>
            )}
            {times > 1 && <span class="mu-times">×{times}</span>}
          </span>
        );
      })}
    </>
  );
}
