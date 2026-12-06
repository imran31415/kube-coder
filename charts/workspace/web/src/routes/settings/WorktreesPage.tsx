import { useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { Drawer } from '../../components/Drawer';
import { MutatorOnly } from '../../components/MutatorOnly';
import { navigate, routeHref } from '../../store/router';
import {
  KEEP_REASON_LABEL,
  diffStatLabel,
  formatBytes,
  formatDuration,
} from '../../util/worktree';
import { useWorktrees, type WorktreesController } from './useWorktrees';
import {
  CleanupSuggestionsPanel,
  IsolationDocsLink,
  OwnerLink,
  RemoveButton,
  RemoveLeftoverButton,
  STATE_PILL,
  SweepButton,
  WorktreeDialogs,
  WorktreeStatPills,
  lastSweepLabel,
} from './WorktreeParts';
import {
  FILTERS,
  SORTS,
  countsLine,
  filterItems,
  groupItems,
  itemIdle,
  itemLive,
  itemName,
  itemSize,
  sortItems,
  summarize,
  toItems,
  warningsFor,
  type WorktreeFilter,
  type WorktreeItem,
  type WorktreeSort,
} from './worktreesView';

/** The expanded half of a row: where it lives and why it is still here. */
function ItemDetails({ it }: { it: WorktreeItem }) {
  if (it.kind === 'leftover') {
    const { item } = it;
    return (
      <dl class="wtm-details">
        <dt>Path</dt><dd class="mono">{item.path}</dd>
        <dt>Contents</dt>
        <dd>{item.has_git ? 'Still a git checkout — may hold uncommitted work.' : 'Not a git checkout.'}</dd>
        {item.modified_at > 0 && (
          <><dt>Last changed</dt><dd>{new Date(item.modified_at * 1000).toLocaleString()}</dd></>
        )}
      </dl>
    );
  }
  const { row } = it;
  const idle = formatDuration(row.idle_seconds);
  const kept = row.keep_reason && KEEP_REASON_LABEL[row.keep_reason];
  return (
    <dl class="wtm-details">
      <dt>Path</dt><dd class="mono">{row.path}</dd>
      {row.port ? <><dt>Port</dt><dd class="mono">{row.port}</dd></> : null}
      {it.state === 'idle' && idle ? <><dt>Idle</dt><dd>{idle}</dd></> : null}
      {row.source_root ? <><dt>From</dt><dd class="mono">{row.source_root}</dd></> : null}
      {kept ? <><dt>Kept</dt><dd>{kept}</dd></> : null}
      {row.dirty_files?.length ? (
        <>
          <dt>Uncommitted</dt>
          <dd class="mono">
            {row.dirty_files.slice(0, 10).join(', ')}
            {row.dirty_files.length > 10 ? `, +${row.dirty_files.length - 10} more` : ''}
          </dd>
        </>
      ) : null}
    </dl>
  );
}

interface ItemRowProps {
  it: WorktreeItem;
  wt: WorktreesController;
  expanded: boolean;
  onToggle: () => void;
  /** Present when the row can be picked for bulk removal. */
  checked?: boolean;
  onCheck?: () => void;
}

/** A compact row that expands to its path, port, keep reason and dirty files. */
function ItemRow({ it, wt, expanded, onToggle, checked, onCheck }: ItemRowProps) {
  const size = formatBytes(itemSize(it) || null);
  const name = itemName(it);
  const pill = it.kind === 'worktree'
    ? STATE_PILL[it.state as keyof typeof STATE_PILL]
    : { tone: 'warn' as const, label: it.item.live ? 'in use' : 'leftover' };
  const idle = it.state === 'idle' ? formatDuration(itemIdle(it)) : '';
  const detailsId = `wtm-details-${it.key.replace(/[^a-zA-Z0-9_-]/g, '-')}`;
  return (
    <li class={`wtm-row ${expanded ? 'wtm-row-open' : ''}`} data-state={it.state}>
      <div class="wtm-row-main">
        <MutatorOnly>
          <span class="wtm-row-check">
            {onCheck && (
              <input
                type="checkbox"
                checked={Boolean(checked)}
                aria-label={`Select ${name}`}
                onChange={onCheck}
              />
            )}
          </span>
        </MutatorOnly>
        <button
          type="button"
          class="wtm-row-toggle"
          aria-expanded={expanded}
          aria-controls={detailsId}
          aria-label={`${expanded ? 'Hide' : 'Show'} details for ${name}`}
          onClick={onToggle}
        >
          <Icon name={expanded ? 'chevron-down' : 'chevron-right'} size={14} />
        </button>
        <div class="wtm-row-text">
          <div class="wtm-row-line">
            <span class="wtm-row-name mono">{name}</span>
            <Pill tone={pill.tone} mono>{pill.label}</Pill>
          </div>
          <div class="wtm-row-meta muted">
            {size && <span class="mono">{size}</span>}
            {it.kind === 'worktree' && it.row.stat && it.row.stat.files_changed > 0 && (
              <span>{diffStatLabel(it.row.stat)}</span>
            )}
            {idle && <span>idle {idle}</span>}
            {it.kind === 'worktree' && it.row.task_id && (
              <span><OwnerLink row={it.row} /></span>
            )}
            {it.kind === 'worktree' && it.row.keep_reason === 'dirty' && <span class="wtm-row-flag">uncommitted changes</span>}
          </div>
        </div>
        <div class="wtm-row-actions">
          {it.kind === 'worktree'
            ? <RemoveButton row={it.row} wt={wt} />
            : <RemoveLeftoverButton item={it.item} wt={wt} />}
        </div>
      </div>
      {expanded && (
        <div class="wtm-row-details" id={detailsId}>
          <ItemDetails it={it} />
        </div>
      )}
    </li>
  );
}

/**
 * Settings → Workspace → Worktrees (#977): the full manager the Settings card
 * links to. Filter by state, sort by size / idle time / name, review and
 * approve cleanup suggestions in a drawer, and remove what nobody needs.
 */
export function WorktreesPage() {
  const wt = useWorktrees();
  const [filter, setFilter] = useState<WorktreeFilter>('all');
  const [sort, setSort] = useState<WorktreeSort>('size');
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [groupOpen, setGroupOpen] = useState<Record<string, boolean>>({});
  const [drawer, setDrawer] = useState(false);
  const [picked, setPicked] = useState<Record<string, boolean>>({});

  const { data } = wt;
  const items = toItems(data);
  const summary = summarize(items);
  const warnings = warningsFor(data, summary);
  const visible = sortItems(filterItems(items, filter), sort);
  const last = lastSweepLabel(wt);
  // The drawer follows the suggestions: it closes by itself once an approved
  // cleanup has run (or the request failed), with nothing left to show.
  const drawerOpen = drawer && (wt.busy === 'suggest' || wt.busy === 'cleanup' || wt.suggestions !== null);

  // Bulk selection: only what no live task is in, and only what is on screen
  // (a filter change never leaves hidden rows silently selected).
  const selectable = visible.filter((it) => !itemLive(it));
  const chosen = selectable.filter((it) => picked[it.key]);
  const chosenBytes = formatBytes(chosen.reduce((a, it) => a + itemSize(it), 0) || null);
  const allChosen = selectable.length > 0 && chosen.length === selectable.length;

  const toggleRow = (key: string) => setOpen((p) => ({ ...p, [key]: !p[key] }));
  const togglePick = (key: string) => setPicked((p) => ({ ...p, [key]: !p[key] }));
  const pickAll = () => setPicked(allChosen ? {} : Object.fromEntries(selectable.map((it) => [it.key, true])));
  function removeChosen() {
    wt.askRemoveMany(chosen.map((it) => ({
      repo: it.kind === 'worktree' ? it.row.repo : it.item.repo,
      slug: it.kind === 'worktree' ? it.row.slug : it.item.slug,
      name: itemName(it),
      size_bytes: itemSize(it) || null,
    })));
  }
  const renderRows = (list: WorktreeItem[]) => (
    <ul class="wtm-list">
      {list.map((it) => (
        <ItemRow
          key={it.key}
          it={it}
          wt={wt}
          expanded={Boolean(open[it.key])}
          onToggle={() => toggleRow(it.key)}
          checked={Boolean(picked[it.key])}
          onCheck={itemLive(it) ? undefined : () => togglePick(it.key)}
        />
      ))}
    </ul>
  );

  async function openSuggestions() {
    setDrawer(true);
    await wt.loadSuggestions();
  }
  function closeDrawer() {
    setDrawer(false);
    wt.closeSuggestions();
  }

  const settingsHref = '/settings/workspace';
  return (
    <div class="wtm-page">
      <a
        class="wtm-back"
        href={routeHref(`${settingsHref}#worktrees`)}
        onClick={(e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
          e.preventDefault();
          navigate(settingsHref);
        }}
      >
        <Icon name="chevron-left" size={14} /> Workspace settings
      </a>

      <section class="settings-section wtm-head">
        <h2 class="settings-section-title">
          Worktrees
          <WorktreeStatPills wt={wt} />
        </h2>
        {data?.available && items.length > 0 && <p class="wtm-counts">{countsLine(summary)}</p>}
        {warnings.length > 0 && (
          <ul class="wtm-warnings">
            {warnings.map((w) => (
              <li key={w.id} class={`wtm-warning wtm-warning-${w.tone}`}>
                <Icon name="info" size={14} /> {w.text}
              </li>
            ))}
          </ul>
        )}
        <p class="settings-row-hint muted">
          Builds started with <strong>Isolated worktree</strong> each get their own folder, branch and
          port under <span class="mono">{data?.root ?? '~/.worktrees'}</span>. Finished ones that
          changed nothing, or whose work is already pushed, are cleaned up automatically; anything
          else stays until you remove it. Removing a worktree never deletes its branch.{' '}
          <IsolationDocsLink />
        </p>
        {last && <p class="settings-row-hint muted">Automatic cleanup last ran {last}.</p>}
        {data && !data.available && (
          <p class="settings-row-hint muted">Worktree isolation is not available in this workspace.</p>
        )}
      </section>

      {data?.available && (
        <section class="settings-section wtm-body">
          <div class="wtm-toolbar" role="toolbar" aria-label="Worktree filters and actions">
            <div class="wtm-chips" role="group" aria-label="Filter by state">
              {FILTERS.map((f) => {
                const n = f.id === 'all' ? items.length : summary.counts[f.id];
                return (
                  <button
                    key={f.id}
                    type="button"
                    class={`wtm-chip ${filter === f.id ? 'wtm-chip-active' : ''}`}
                    aria-pressed={filter === f.id}
                    onClick={() => setFilter(f.id)}
                  >
                    {f.label} <span class="wtm-chip-n">{n}</span>
                  </button>
                );
              })}
            </div>
            <div class="wtm-toolbar-end">
              <label class="wtm-sort">
                <span class="muted">Sort</span>
                <select
                  value={sort}
                  aria-label="Sort worktrees"
                  onChange={(e) => setSort((e.currentTarget as HTMLSelectElement).value as WorktreeSort)}
                >
                  {SORTS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
                </select>
              </label>
              <MutatorOnly>
                <Button
                  type="button"
                  disabled={wt.busy === 'suggest' || wt.busy === 'cleanup'}
                  onClick={() => void openSuggestions()}
                >
                  {wt.busy === 'suggest' ? 'Checking…' : 'Suggest cleanup'}
                </Button>
                <SweepButton wt={wt} />
              </MutatorOnly>
            </div>
          </div>

          {selectable.length > 0 && (
            <MutatorOnly>
              <div class="wtm-bulk">
                <label class="wtm-bulk-label">
                  <input
                    type="checkbox"
                    checked={allChosen}
                    ref={(el) => { if (el) el.indeterminate = chosen.length > 0 && !allChosen; }}
                    onChange={pickAll}
                  />{' '}
                  {chosen.length
                    ? `${chosen.length} selected${chosenBytes ? ` (${chosenBytes})` : ''}`
                    : `Select all ${selectable.length} that can be removed`}
                </label>
                <Button
                  type="button"
                  variant="danger"
                  size="sm"
                  disabled={chosen.length === 0 || wt.busy === 'bulk'}
                  onClick={removeChosen}
                >
                  <Icon name="trash" size={14} /> {wt.busy === 'bulk' ? 'Removing…' : 'Remove selected'}
                </Button>
              </div>
            </MutatorOnly>
          )}

          {items.length === 0 ? (
            <p class="settings-row-hint muted wtm-empty">No worktrees yet.</p>
          ) : visible.length === 0 ? (
            <p class="settings-row-hint muted wtm-empty">Nothing in this state.</p>
          ) : filter === 'all' ? (
            groupItems(visible).map((g) => {
              const isOpen = groupOpen[g.id] ?? !g.collapsedByDefault;
              const bytes = formatBytes(g.items.reduce((a, it) => a + itemSize(it), 0) || null);
              return (
                <div class="wtm-group" key={g.id} data-group={g.id}>
                  <button
                    type="button"
                    class="wtm-group-head"
                    aria-expanded={isOpen}
                    onClick={() => setGroupOpen((p) => ({ ...p, [g.id]: !isOpen }))}
                  >
                    <Icon name={isOpen ? 'chevron-down' : 'chevron-right'} size={14} />
                    <span class="wtm-group-title">{g.title}</span>
                    <span class="muted">{g.items.length}{bytes ? ` · ${bytes}` : ''}</span>
                  </button>
                  {isOpen && g.hint && <p class="settings-row-hint muted wtm-group-hint">{g.hint}</p>}
                  {isOpen && renderRows(g.items)}
                </div>
              );
            })
          ) : (
            renderRows(visible)
          )}
        </section>
      )}

      <Drawer open={drawerOpen} onClose={closeDrawer} title="Cleanup suggestions" width={480}>
        <p class="settings-row-hint muted">
          Idle Builds, merged worktrees and leftover folders that are safe to remove, with disk
          space and reasons. Nothing is removed until you approve it.
        </p>
        {wt.busy === 'suggest' && !wt.suggestions ? (
          <p class="settings-row-hint muted">Checking…</p>
        ) : (
          <div class="settings-subs"><CleanupSuggestionsPanel wt={wt} /></div>
        )}
      </Drawer>

      <WorktreeDialogs wt={wt} />
    </div>
  );
}
