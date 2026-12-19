import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import {
  filteredMemories,
  memoryFilter,
  memoryNamespaceFacet,
  memories,
  namespaces,
  selectedMemory,
  selectMemory,
  loadSelected,
  startMemoryPolling,
  stopMemoryPolling,
  removeMemory,
  saveMemory,
  unlinkRelationAndRefresh,
  exportMemoriesToFile,
  importMemoriesFromObject,
  memoryExporting,
  memoryImporting,
  memoryDraft,
  needsReviewOnly,
  needsReviewCount,
  confirmMemory,
} from '../../store/memory';
import {
  activeProject,
  defaultMemoryNamespace,
  refreshProjects,
} from '../../store/projects';
import { sheetOpen, drawerOpen, type DrawerKey } from '../../store/ui';
import { currentSearch, navigate } from '../../store/router';
import { agoLabel } from '../../api/scans';
import { AppLink } from '../../components/AppLink';
import { useIsMobile } from '../../hooks/useMediaQuery';
import { Button } from '../../components/primitives/Button';
import { Input } from '../../components/primitives/Input';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { EmptyState } from '../../components/primitives/EmptyState';
import { CardListSkeleton } from '../../components/primitives/Skeleton';
import { Drawer } from '../../components/Drawer';
import { BottomSheet } from '../../components/BottomSheet';
import { MutatorOnly } from '../../components/MutatorOnly';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import {
  getMemoryHistory,
  getMemoryRelations,
  getMemoryUsedBy,
  memoryHref,
  type MemoryUser,
  type MemoryVia,
  type MemoryRecord,
  type MemoryRelation,
  type MemoryUpsertInput,
  type MemoryExport,
  type MemoryImportMode,
} from '../../api/memory';
import { MemoryGraph } from './MemoryGraph';
import './memory.css';

type MemoryView = 'list' | 'graph';

export function MemoryRoute() {
  const isMobile = useIsMobile();
  const [editing, setEditing] = useState<MemoryUpsertInput | null>(null);
  // Whether the form writes a new memory; picks the drawer's title.
  const [editingNew, setEditingNew] = useState(true);
  // Default to graph — the relationship map gives a faster sense of the
  // memory store at a glance. Auto-swaps to list when the user picks a
  // node (so the detail pane on the right has room to render) and back
  // to graph when they clear selection. The view tabs still let them
  // override manually at any time.
  const [view, setView] = useState<MemoryView>('graph');
  useEffect(() => {
    if (selectedMemory.value && view === 'graph') setView('list');
    else if (!selectedMemory.value && view === 'list') setView('graph');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedMemory.value]);

  useEffect(() => {
    startMemoryPolling(30000);
    // The registry backs the new-memory namespace default (#358) — this tab has
    // its own bootstrap, so it can't rely on the CTO page having loaded it.
    void refreshProjects();
    return () => stopMemoryPolling();
  }, []);

  // A link from elsewhere opens one memory: /memory?namespace=…&key=… (#955).
  // The query is cleared once handled, so following the same link again
  // re-opens it even after the user picked something else.
  const search = currentSearch.value;
  useEffect(() => {
    const params = new URLSearchParams(search);
    const ns = params.get('namespace');
    const key = params.get('key');
    if (!ns || !key) return;
    void loadSelected(ns, key);
    if (isMobile) sheetOpen.value = 'memory-detail';
    navigate('/memory', true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search]);

  // A pre-filled New-memory form from another page, taken once (#956:
  // Mission Control's "Save as known failure").
  const draft = memoryDraft.value;
  useEffect(() => {
    if (!draft) return;
    memoryDraft.value = null;
    // It arrives with a key; it is an edit only if that memory exists.
    setEditingNew(!memories.value.some(
      (m) => m.namespace === draft.namespace && m.key === draft.key));
    setEditing(draft);
    drawerOpen.value = 'memory-edit' as DrawerKey;
  }, [draft]);

  // The project a new memory is filed under, if any — also drives the hint on
  // the New-memory button so the default namespace isn't a surprise.
  const project = activeProject();

  function onNew() {
    setEditingNew(true);
    setEditing({
      // Default to the active project's namespace (#358); `user.` outside one.
      // What a memory is written under is what a later project chat can recall,
      // because injection is namespace-scoped (#359).
      namespace: defaultMemoryNamespace(),
      key: '',
      value: '',
      kind: 'semantic',
      importance: 0.6,
    });
    drawerOpen.value = 'memory-edit' as DrawerKey;
  }
  function onEdit(m: MemoryRecord) {
    setEditingNew(false);
    setEditing({
      namespace: m.namespace,
      key: m.key,
      value: m.value ?? '',
      kind: m.kind,
      importance: m.importance,
      tags: m.tags_list ?? [],
    });
    drawerOpen.value = 'memory-edit' as DrawerKey;
  }
  function onRowClick(m: MemoryRecord) {
    selectMemory(m);
    void loadSelected(m.namespace, m.key);
    if (isMobile) sheetOpen.value = 'memory-detail';
  }

  const list = filteredMemories.value;
  const formTitle = editingNew ? 'New memory' : 'Edit memory';
  const filtering = Boolean(memoryFilter.value || memoryNamespaceFacet.value
    || needsReviewOnly.value);

  return (
    <div class="route route-memory">
      <header class="route-header route-header-with-action">
        <div>
          <h1 class="route-title">Memory</h1>
          <p class="route-subtitle muted">
            Facts that persist across sessions — {memories.value.length} entries, filterable by namespace and content.
            {project && (
              <>
                {' '}
                New entries default to{' '}
                <span class="mono">{project.memory_namespace}</span> — the{' '}
                {project.name} project's namespace.
              </>
            )}
          </p>
        </div>
        <div class="mem-header-actions">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void exportMemoriesToFile()}
            disabled={memoryExporting.value}
            title="Download all memories + relations as JSON"
          >
            <Icon name="download" size={12} /> Export
          </Button>
          <MutatorOnly>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => (drawerOpen.value = 'memory-import' as DrawerKey)}
            >
              <Icon name="upload" size={12} /> Import
            </Button>
          </MutatorOnly>
          <MutatorOnly>
            <Button
              variant="secondary"
              size="sm"
              onClick={onNew}
              title={`New memory under ${defaultMemoryNamespace()}${
                project ? ` (${project.name})` : ''
              } — editable before saving`}
            >
              <Icon name="plus" size={12} /> New memory
            </Button>
          </MutatorOnly>
        </div>
      </header>

      <div class="mem-layout">
        {/* Master pane: on desktop always shows the searchable list. On
            mobile the detail pane is hidden, so we also render the view
            tabs HERE and let the Graph swap into the master (otherwise
            mobile users had no way to reach the Graph at all). */}
        <div class="mem-master">
          {isMobile && <MemoryViewTabs view={view} onChange={setView} />}
          {(!isMobile || view === 'list') ? (
            <>
              <MemoryToolbar />
              {list.length === 0 ? (
                <EmptyState
                  icon={<Icon name="memory" size={24} />}
                  title={filtering ? 'No matches' : 'No memories yet'}
                  description={
                    filtering
                      ? 'Try clearing the filter.'
                      : 'Memories persist facts about you and your projects across Claude sessions.'
                  }
                  action={
                    !filtering && (
                      <MutatorOnly>
                        <Button variant="primary" onClick={onNew}>
                          <Icon name="plus" size={14} /> Create one
                        </Button>
                      </MutatorOnly>
                    )
                  }
                />
              ) : (
                <MemoryList list={list} onRowClick={onRowClick} onEdit={onEdit} />
              )}
            </>
          ) : (
            <MemoryGraph
              memories={list}
              selectedId={selectedMemory.value?.id ?? null}
              onSelect={(m) => {
                // On mobile, picking a node should open the detail sheet
                // since the master is currently showing the graph itself.
                onRowClick(m);
              }}
            />
          )}
        </div>
        {!isMobile && (
          <div class="mem-detail-pane">
            <MemoryViewTabs view={view} onChange={setView} />
            {view === 'graph' ? (
              <MemoryGraph
                memories={list}
                selectedId={selectedMemory.value?.id ?? null}
                onSelect={onRowClick}
              />
            ) : (
              <MemoryDetail onEdit={onEdit} />
            )}
          </div>
        )}
      </div>

      <BottomSheet
        ariaLabel="Memory details"
        open={isMobile && sheetOpen.value === 'memory-detail'}
        onClose={() => {
          sheetOpen.value = null;
          selectMemory(null);
        }}
        initialSnap="full"
      >
        <MemoryDetail onEdit={onEdit} />
      </BottomSheet>

      <Drawer
        open={drawerOpen.value === ('memory-import' as DrawerKey)}
        onClose={() => (drawerOpen.value = null)}
        title="Import memories"
        width={480}
      >
        <ImportPanel onClose={() => (drawerOpen.value = null)} />
      </Drawer>

      {!isMobile ? (
        <Drawer
          open={drawerOpen.value === ('memory-edit' as DrawerKey)}
          onClose={() => (drawerOpen.value = null)}
          title={formTitle}
          width={560}
        >
          {editing && (
            <MemoryForm
              initial={editing}
              onCancel={() => (drawerOpen.value = null)}
              onSubmit={async (input) => {
                const m = await saveMemory(input);
                if (m) {
                  drawerOpen.value = null;
                  setEditing(null);
                }
              }}
            />
          )}
        </Drawer>
      ) : (
        <BottomSheet
          open={drawerOpen.value === ('memory-edit' as DrawerKey)}
          onClose={() => (drawerOpen.value = null)}
          initialSnap="full"
          title={formTitle}
        >
          {editing && (
            <MemoryForm
              initial={editing}
              onCancel={() => (drawerOpen.value = null)}
              onSubmit={async (input) => {
                const m = await saveMemory(input);
                if (m) {
                  drawerOpen.value = null;
                  setEditing(null);
                  // Mobile-only: the master/detail layout doesn't render on
                  // phones, so we open the detail sheet so the user sees
                  // what they just saved instead of landing on the list.
                  sheetOpen.value = 'memory-detail';
                }
              }}
            />
          )}
        </BottomSheet>
      )}
    </div>
  );
}

function MemoryViewTabs({ view, onChange }: { view: MemoryView; onChange: (v: MemoryView) => void }) {
  return (
    <div class="mem-view-tabs" role="tablist" aria-label="Memory view">
      {(['list', 'graph'] as MemoryView[]).map((v) => (
        <button
          key={v}
          role="tab"
          aria-selected={view === v}
          class={`mem-view-tab ${view === v ? 'mem-view-tab-active' : ''}`}
          onClick={() => onChange(v)}
        >
          {v === 'list' ? 'List' : 'Graph'}
        </button>
      ))}
    </div>
  );
}

function MemoryToolbar() {
  const ns = namespaces.value;
  const reviewCount = needsReviewCount.value;
  // Decouple the visible input value from the filter signal so fast typing
  // doesn't re-run `filteredMemories` (and its substring scan over the value
  // bodies) on every keystroke. 120ms feels instantaneous and lets a typical
  // word complete before the list re-filters.
  const [draft, setDraft] = useState(memoryFilter.value);
  useEffect(() => {
    if (draft === memoryFilter.value) return;
    const id = window.setTimeout(() => {
      memoryFilter.value = draft;
    }, 120);
    return () => window.clearTimeout(id);
  }, [draft]);
  // Keep the input in sync when the signal is cleared externally (e.g. by
  // the EmptyState "clear filter" action) — without this, the visible
  // value would silently drift from the actual filter.
  useEffect(() => {
    if (memoryFilter.value !== draft) setDraft(memoryFilter.value);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [memoryFilter.value]);
  return (
    <div class="mem-toolbar">
      <Input
        fullWidth
        placeholder="Search namespace, key, or content…"
        value={draft}
        onInput={(e) => setDraft((e.target as HTMLInputElement).value)}
        aria-label="Filter memories"
      />
      <div class="mem-namespace-row" role="group" aria-label="Namespace facets">
        {(reviewCount > 0 || needsReviewOnly.value) && (
          <button
            class={`mem-ns mem-ns-review ${needsReviewOnly.value ? 'mem-ns-active' : ''}`}
            aria-pressed={needsReviewOnly.value}
            title="Reported wrong or out of date by an agent, or naming files that are gone"
            onClick={() => (needsReviewOnly.value = !needsReviewOnly.value)}
          >
            Needs review ({reviewCount})
          </button>
        )}
        <button
          class={`mem-ns ${memoryNamespaceFacet.value == null ? 'mem-ns-active' : ''}`}
          aria-pressed={memoryNamespaceFacet.value == null}
          onClick={() => (memoryNamespaceFacet.value = null)}
        >
          All
        </button>
        {ns.map((n) => (
          <button
            key={n}
            class={`mem-ns ${memoryNamespaceFacet.value === n ? 'mem-ns-active' : ''}`}
            aria-pressed={memoryNamespaceFacet.value === n}
            onClick={() => (memoryNamespaceFacet.value = memoryNamespaceFacet.value === n ? null : n)}
          >
            {n}
          </button>
        ))}
      </div>
    </div>
  );
}

function MemoryList({ list, onRowClick }: { list: MemoryRecord[]; onRowClick: (m: MemoryRecord) => void; onEdit: (m: MemoryRecord) => void }) {
  return (
    <ul class="mem-list" role="list">
      {list.map((m) => {
        const active = selectedMemory.value?.id === m.id;
        const importance = Math.round(m.importance * 100);
        return (
          <li key={m.id}>
            <button class={`mem-row ${active ? 'mem-row-active' : ''}`} aria-current={active ? 'true' : undefined} onClick={() => onRowClick(m)}>
              <div class="mem-row-head">
                <span class="mem-row-ns mono">{m.namespace}.{m.key}</span>
                <Pill tone="neutral" mono>{m.kind}</Pill>
                <ReviewBadge m={m} />
                <span class="mem-row-imp muted mono">{importance}%</span>
              </div>
              <div class="mem-row-value muted">{(m.value ?? '').slice(0, 180)}{(m.value ?? '').length > 180 ? '…' : ''}</div>
              {(m.tags_list?.length ?? 0) > 0 && (
                <div class="mem-row-tags">
                  {m.tags_list!.slice(0, 4).map((t) => (
                    <span class="mem-tag" key={t}>#{t}</span>
                  ))}
                  {m.tags_list!.length > 4 && <span class="muted">+{m.tags_list!.length - 4}</span>}
                </div>
              )}
            </button>
          </li>
        );
      })}
    </ul>
  );
}

/** The one marker a row shows when it needs a person's look (#956). */
function ReviewBadge({ m }: { m: MemoryRecord }) {
  if (m.review?.verdict === 'wrong') return <Pill tone="danger">Marked wrong</Pill>;
  if (m.review?.verdict === 'stale') return <Pill tone="warn">Marked stale</Pill>;
  if (m.stale_refs.length > 0) return <Pill tone="warn">Missing file</Pill>;
  return null;
}

/** The Build or chat that reported a memory, from `review.by` (#956). */
function reporter(by: string): { label: string; path: string | null } {
  const [kind, id] = [by.slice(0, by.indexOf(':')), by.slice(by.indexOf(':') + 1)];
  if (kind === 'task' && id) return { label: 'a Build', path: `/tasks/${encodeURIComponent(id)}` };
  if (kind === 'thread' && id) return { label: 'a chat', path: `/hypervisor/${encodeURIComponent(id)}` };
  return { label: 'an agent', path: null };
}

/**
 * Why this memory needs a look (#956): an agent's report, files that are
 * gone, or both. "Looks right" clears a report; Edit fixes the memory,
 * which clears it too. A failure is one line + Retry.
 */
function ReviewNotice({ m, onEdit }: { m: MemoryRecord; onEdit: (m: MemoryRecord) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!m.review && m.stale_refs.length === 0) return null;

  async function confirm() {
    setBusy(true);
    setError(null);
    setError(await confirmMemory(m.namespace, m.key));
    setBusy(false);
  }

  const review = m.review;
  const who = review ? reporter(review.by) : null;
  return (
    <div class={`md-review md-review-${review?.verdict ?? 'stale'}`}>
      {review && who && (
        <p class="md-review-line">
          <strong>{review.verdict === 'wrong' ? 'Marked wrong' : 'Marked stale'}</strong>
          {' by '}
          {who.path ? <AppLink path={who.path}>{who.label}</AppLink> : who.label}
          {review.at ? ` · ${agoLabel(review.at)}` : ''}
          {review.note ? `: ${review.note}` : ''}
        </p>
      )}
      {m.stale_refs.length > 0 && (
        <p class="md-review-line">
          Names files that no longer exist:{' '}
          <span class="mono">{m.stale_refs.join(', ')}</span>
        </p>
      )}
      <MutatorOnly>
        <div class="md-review-actions">
          {review && (
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void confirm()}>
              {busy ? 'Saving…' : 'Looks right'}
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => onEdit(m)}>Edit</Button>
        </div>
      </MutatorOnly>
      {error && (
        <p class="md-usedby-error" role="alert">
          {error}{' '}
          <button type="button" class="md-usedby-retry" onClick={() => void confirm()}>
            Retry
          </button>
        </p>
      )}
    </div>
  );
}

type MemTab = 'value' | 'history' | 'relations' | 'usedBy';

const TAB_LABEL: Record<MemTab, string> = {
  value: 'Value', history: 'History', relations: 'Relations', usedBy: 'Used by',
};

/** How one Build, chat or person used a memory, in plain words (#955). */
const USE_WORDS: [MemoryVia, (n: number) => string][] = [
  ['inject', (n) => (n > 1 ? `given at start ×${n}` : 'given at start')],
  ['recall', (n) => (n > 1 ? `looked up ×${n}` : 'looked up')],
  ['write', (n) => (n > 1 ? `saved ×${n}` : 'saved')],
  ['feedback', (n) => (n > 1 ? `rated it ×${n}` : 'rated it')],
  ['read', (n) => (n > 1 ? `read ×${n}` : 'read')],
  ['search_hit', (n) => `in ${n} search${n === 1 ? '' : 'es'}`],
  ['view', (n) => (n > 1 ? `opened ${n} times` : 'opened')],
];

function usesText(uses: MemoryUser['uses']): string {
  const text = USE_WORDS.filter(([via]) => uses[via])
    .map(([via, words]) => words(uses[via] as number)).join(' · ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A Build or chat that still exists: what it is, and where its page is. */
function userLink(u: MemoryUser): { kind: string; path: string } | null {
  if (!u.linkable) return null;
  if (u.ref_kind === 'task') return { kind: 'Build', path: `/tasks/${encodeURIComponent(u.ref_id)}` };
  if (u.ref_kind === 'thread') return { kind: 'Chat', path: `/hypervisor/${encodeURIComponent(u.ref_id)}` };
  return null;
}

function MemoryDetail({ onEdit }: { onEdit: (m: MemoryRecord) => void }) {
  const m = selectedMemory.value;
  const [tab, setTab] = useState<MemTab>('value');
  const [history, setHistory] = useState<MemoryRecord[] | null>(null);
  const [relations, setRelations] = useState<MemoryRelation[] | null>(null);
  // null = not loaded yet; 'error' = the last load failed (Retry clears it).
  const [usedBy, setUsedBy] = useState<MemoryUser[] | 'error' | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const cacheKey = useMemo(() => (m ? `${m.namespace}/${m.key}` : ''), [m]);
  const shownKey = useRef(cacheKey);
  shownKey.current = cacheKey;

  function reloadRelations() {
    if (!m) return;
    getMemoryRelations(m.namespace, m.key)
      .then(setRelations)
      .catch(() => setRelations([]));
  }

  // Reset only when a different memory is opened: on first mount the state
  // is already fresh, and a deferred reset could undo a quick first click.
  const openedKey = useRef(cacheKey);
  useEffect(() => {
    if (openedKey.current === cacheKey) return;
    openedKey.current = cacheKey;
    setHistory(null);
    setRelations(null);
    setUsedBy(null);
    setTab('value');
  }, [cacheKey]);

  useEffect(() => {
    if (!m) return;
    if (tab === 'history' && history == null) {
      getMemoryHistory(m.namespace, m.key)
        .then((r) => setHistory(r.versions))
        .catch(() => setHistory([]));
    }
    if (tab === 'relations' && relations == null) {
      reloadRelations();
    }
    if (tab === 'usedBy' && usedBy == null) {
      // Drop the answer if another memory was opened meanwhile.
      const forKey = cacheKey;
      getMemoryUsedBy(m.namespace, m.key)
        .then((rows) => { if (forKey === shownKey.current) setUsedBy(rows); })
        .catch(() => { if (forKey === shownKey.current) setUsedBy('error'); });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, m, history, relations, usedBy]);

  if (!m) {
    return (
      <EmptyState
        icon={<Icon name="memory" size={24} />}
        title="Select a memory"
        description="Pick a memory from the list to view its full value, version history, and relations."
      />
    );
  }
  return (
    <article class="md">
      <header class="md-header">
        <div class="md-headline">
          <span class="md-ns mono">{m.namespace}.{m.key}</span>
          <Pill tone="neutral" mono>{m.kind}</Pill>
        </div>
        <div class="md-actions">
          <MutatorOnly>
            <Button size="sm" variant="ghost" onClick={() => onEdit(m)}>Edit</Button>
            <Button
              size="sm"
              variant="danger"
              onClick={() => setConfirmDelete(true)}
            >
              Delete
            </Button>
            <ConfirmDialog
              open={confirmDelete}
              title={`Delete ${m.namespace}.${m.key}?`}
              body="It will be soft-deleted and remain in history — you can restore from the History tab."
              confirmLabel="Delete"
              destructive
              onConfirm={() => {
                setConfirmDelete(false);
                void removeMemory(m.namespace, m.key);
              }}
              onCancel={() => setConfirmDelete(false)}
            />
          </MutatorOnly>
        </div>
      </header>
      <div class="md-meta muted">
        importance {typeof m.importance === 'number' ? `${Math.round(m.importance * 100)}%` : '—'}
        {typeof m.version === 'number' ? ` · v${m.version}` : ''}
        {typeof m.access_count === 'number' && m.access_count > 0 && (
          <span title="Times an agent looked it up or was given it. Opening it here doesn't count.">
            {` · used ${m.access_count} ${m.access_count === 1 ? 'time' : 'times'}`}
          </span>
        )}
        {typeof m.updated_at === 'number'
          ? ` · updated ${new Date(m.updated_at * 1000).toLocaleString()}`
          : ''}
      </div>
      <nav class="md-tabs" role="tablist">
        {(['value', 'history', 'relations', 'usedBy'] as MemTab[]).map((id) => {
          const loaded = id === 'history' ? history
            : id === 'relations' ? relations
              : id === 'usedBy' && Array.isArray(usedBy) ? usedBy : null;
          return (
            <button
              key={id}
              role="tab"
              aria-selected={tab === id}
              class={`td-tab ${tab === id ? 'td-tab-active' : ''}`}
              onClick={() => setTab(id)}
            >
              {TAB_LABEL[id]}{loaded ? ` (${loaded.length})` : ''}
            </button>
          );
        })}
      </nav>
      {tab === 'value' && (
        <>
          <ReviewNotice key={cacheKey} m={m} onEdit={onEdit} />
          <pre class="md-value">{m.value ?? ''}</pre>
          {(m.tags_list?.length ?? 0) > 0 && (
            <div class="md-tags">
              {m.tags_list!.map((t) => (
                <span key={t} class="mem-tag">#{t}</span>
              ))}
            </div>
          )}
          {m.source && <div class="md-source muted mono">source: {m.source}</div>}
        </>
      )}
      {tab === 'history' && (
        <div class="md-tab-body">
          {history == null ? (
            <CardListSkeleton count={3} compact label="Loading version history…" />
          ) : history.length === 0 ? (
            <p class="muted">No previous versions.</p>
          ) : (
            <ol class="md-history">
              {history.map((v) => (
                <li key={v.version} class="md-history-item">
                  <div class="md-history-head">
                    <Pill tone="neutral" mono>v{v.version}</Pill>
                    <span class="muted mono">{new Date(v.updated_at * 1000).toLocaleString()}</span>
                  </div>
                  <pre class="md-history-value">{(v.value ?? '').slice(0, 600)}{(v.value ?? '').length > 600 ? '…' : ''}</pre>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
      {tab === 'relations' && (
        <div class="md-tab-body">
          {relations == null ? (
            <CardListSkeleton count={3} compact label="Loading relations…" />
          ) : relations.length === 0 ? (
            <p class="muted">No relations recorded for this entry yet.</p>
          ) : (
            <ul class="md-relations">
              {relations.map((r) => (
                <li key={r.id} class="md-relation">
                  <span class="md-relation-edge">
                    {r.kind === 'supersedes' ? (
                      // A newer memory replaced an older one (#956).
                      <span class="md-relation-replace">
                        {r.direction === 'out' ? 'Replaces ' : 'Replaced by '}
                      </span>
                    ) : (
                      <>
                        <Pill tone="info" mono>{r.kind}</Pill>
                        {/* Direction: → this memory references the other; ←
                            it is referenced by it. Only outgoing ('out') edges
                            are removable from here (unlink is scoped to the src),
                            so the incoming ones omit the button. */}
                        {r.direction === 'out' ? ' → ' : ' ← '}
                      </>
                    )}
                    {r.other_deleted ? (
                      <span class="mono muted">{r.other_namespace}.{r.other_key} (deleted)</span>
                    ) : (
                      <AppLink class="mono md-relation-link" path={memoryHref(r.other_namespace, r.other_key)}>
                        {r.other_namespace}.{r.other_key}
                      </AppLink>
                    )}
                    {r.kind !== 'supersedes' && (
                      <span class="muted mono"> · w{r.weight.toFixed(2)}</span>
                    )}
                  </span>
                  {r.direction === 'out' && (
                    <MutatorOnly>
                      <button
                        class="md-relation-unlink"
                        title="Remove this relation"
                        aria-label={`Remove relation ${r.kind} to ${r.other_namespace}.${r.other_key}`}
                        onClick={async () => {
                          const ok = await unlinkRelationAndRefresh(m.namespace, m.key, r.id);
                          if (ok) reloadRelations();
                        }}
                      >
                        <Icon name="unlink" size={13} />
                      </button>
                    </MutatorOnly>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {tab === 'usedBy' && (
        <div class="md-tab-body">
          {usedBy == null ? (
            <CardListSkeleton count={3} compact label="Loading references…" />
          ) : usedBy === 'error' ? (
            <p class="md-usedby-error" role="alert">
              Couldn't load who used it.{' '}
              <button type="button" class="md-usedby-retry" onClick={() => setUsedBy(null)}>
                Retry
              </button>
            </p>
          ) : usedBy.length === 0 ? (
            <p class="muted">No build or chat has used this yet.</p>
          ) : (
            <ul class="md-usedby">
              {usedBy.map((u) => {
                const link = userLink(u);
                return (
                  <li key={`${u.ref_kind}:${u.ref_id}`} class="md-usedby-item">
                    {link ? (
                      <span class="md-usedby-who">
                        <span class="md-usedby-kind muted">{link.kind}</span>
                        <AppLink class="md-usedby-link" path={link.path}>{u.label}</AppLink>
                      </span>
                    ) : <span class="md-usedby-who">{u.label}</span>}
                    <span class="md-usedby-how muted">
                      {usesText(u.uses)} · {agoLabel(u.last_at)}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </article>
  );
}

function ImportPanel({ onClose }: { onClose: () => void }) {
  const [parsed, setParsed] = useState<MemoryExport | null>(null);
  const [fileName, setFileName] = useState('');
  const [mode, setMode] = useState<MemoryImportMode>('merge');
  const [error, setError] = useState<string | null>(null);

  function onFile(e: Event) {
    const file = (e.target as HTMLInputElement).files?.[0];
    if (!file) return;
    setFileName(file.name);
    setError(null);
    setParsed(null);
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const data = JSON.parse(String(reader.result)) as MemoryExport;
        if (!data || !Array.isArray(data.memories)) {
          throw new Error('not a memory export (missing "memories" array)');
        }
        setParsed(data);
      } catch (err) {
        setError(err instanceof Error ? err.message : 'invalid JSON file');
      }
    };
    reader.onerror = () => setError('could not read file');
    reader.readAsText(file);
  }

  const count = parsed?.memories?.length ?? 0;
  const relCount = parsed?.relations?.length ?? 0;

  return (
    <div class="mf">
      <p class="muted">
        Load a corpus exported from this or another workspace. Memories are
        matched by <span class="mono">namespace.key</span>.
      </p>

      <label class="mf-field">
        <span class="mf-label">Export file (.json)</span>
        <input type="file" accept="application/json,.json" onChange={onFile} />
      </label>

      {error && <p class="md-import-error">⚠ {error}</p>}
      {parsed && (
        <p class="muted">
          <span class="mono">{fileName}</span> — {count} memories, {relCount} relations
        </p>
      )}

      <fieldset class="mf-field mem-import-mode">
        <span class="mf-label">On conflict</span>
        <label class="mem-radio">
          <input type="radio" name="import-mode" checked={mode === 'merge'} onChange={() => setMode('merge')} />
          <span><strong>Merge</strong> — overwrite existing entries</span>
        </label>
        <label class="mem-radio">
          <input type="radio" name="import-mode" checked={mode === 'skip'} onChange={() => setMode('skip')} />
          <span><strong>Skip</strong> — keep existing, add only new</span>
        </label>
      </fieldset>

      <div class="mf-actions">
        <Button variant="ghost" type="button" onClick={onClose}>Cancel</Button>
        <Button
          variant="primary"
          type="button"
          disabled={!parsed || memoryImporting.value}
          onClick={async () => {
            if (!parsed) return;
            const ok = await importMemoriesFromObject(parsed, mode);
            if (ok) onClose();
          }}
        >
          <Icon name="upload" size={14} /> Import {count > 0 ? count : ''}
        </Button>
      </div>
    </div>
  );
}

function MemoryForm({
  initial,
  onSubmit,
  onCancel,
}: {
  initial: MemoryUpsertInput;
  onSubmit: (input: MemoryUpsertInput) => void | Promise<void>;
  onCancel: () => void;
}) {
  const [namespace, setNamespace] = useState(initial.namespace);
  const [key, setKey] = useState(initial.key);
  const [value, setValue] = useState(initial.value);
  const [kind, setKind] = useState(initial.kind ?? 'semantic');
  const [importance, setImportance] = useState(initial.importance ?? 0.6);
  const [tags, setTags] = useState((initial.tags ?? []).join(', '));
  const [expires, setExpires] = useState<number | ''>('');
  const [busy, setBusy] = useState(false);

  const valid = /^[a-z0-9._-]+$/i.test(namespace) && /^[a-z0-9._-]+$/i.test(key) && value.trim().length > 0;

  async function onFormSubmit(e: Event) {
    e.preventDefault();
    if (!valid) return;
    setBusy(true);
    await onSubmit({
      namespace,
      key,
      value,
      kind,
      importance,
      tags: tags.split(',').map((t) => t.trim()).filter(Boolean),
      ...(expires === '' ? {} : { expires_in_days: Number(expires) }),
    });
    setBusy(false);
  }

  return (
    <form class="mf" onSubmit={onFormSubmit}>
      <div class="mf-row">
        <label class="mf-field">
          <span class="mf-label">Namespace</span>
          <Input
            fullWidth
            value={namespace}
            placeholder="user.preferences"
            onInput={(e) => setNamespace((e.target as HTMLInputElement).value)}
            required
          />
        </label>
        <label class="mf-field">
          <span class="mf-label">Key</span>
          <Input
            fullWidth
            value={key}
            placeholder="editor"
            onInput={(e) => setKey((e.target as HTMLInputElement).value)}
            required
          />
        </label>
      </div>

      <label class="mf-field">
        <span class="mf-label">Value</span>
        <textarea
          class="mf-textarea"
          value={value}
          rows={6}
          required
          placeholder="A concise fact, one sentence ideally."
          onInput={(e) => setValue((e.target as HTMLTextAreaElement).value)}
        />
      </label>

      <div class="mf-row">
        <label class="mf-field">
          <span class="mf-label">Kind</span>
          <select class="mf-select" value={kind} onChange={(e) => setKind((e.target as HTMLSelectElement).value)}>
            <option value="semantic">semantic — facts</option>
            <option value="episodic">episodic — events</option>
            <option value="procedural">procedural — how-tos</option>
          </select>
        </label>
        <label class="mf-field">
          <span class="mf-label">Importance ({Math.round(importance * 100)}%)</span>
          <input
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={importance}
            onInput={(e) => setImportance(Number((e.target as HTMLInputElement).value))}
          />
        </label>
      </div>

      <div class="mf-row">
        <label class="mf-field">
          <span class="mf-label">Tags (comma-separated)</span>
          <Input
            fullWidth
            value={tags}
            placeholder="work, deadline"
            onInput={(e) => setTags((e.target as HTMLInputElement).value)}
          />
        </label>
        <label class="mf-field">
          <span class="mf-label">Expires in (days)</span>
          <Input
            fullWidth
            type="number"
            placeholder="never"
            value={expires === '' ? '' : String(expires)}
            onInput={(e) => {
              const v = (e.target as HTMLInputElement).value;
              setExpires(v === '' ? '' : Number(v));
            }}
          />
        </label>
      </div>

      <div class="mf-actions">
        <Button variant="ghost" type="button" onClick={onCancel}>Cancel</Button>
        <Button variant="primary" type="submit" disabled={!valid || busy}>
          <Icon name="check" size={14} /> Save memory
        </Button>
      </div>
    </form>
  );
}
