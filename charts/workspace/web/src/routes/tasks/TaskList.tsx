import { liveAuth } from '../../util/providerAuth';
import { useEffect, useRef } from 'preact/hooks';
import {
  filteredTasks,
  selectedTaskId,
  selectTask,
  startTaskPolling,
  stopTaskPolling,
  taskFilter,
  taskStatusFilter,
  taskStatusFilterEffective,
  tasks,
  tasksError,
  tasksLastFetch,
  tasksLoading,
  taskCounts,
} from '../../store/tasks';
import { navigate } from '../../store/router';
import { sheetOpen } from '../../store/ui';
import { Input } from '../../components/primitives/Input';
import { Pill } from '../../components/primitives/Pill';
import { ProviderAuthBadge } from '../../components/ProviderAuthCard';
import { Icon } from '../../components/Icon';
import { useIsMobile } from '../../hooks/useMediaQuery';
import { EmptyState } from '../../components/primitives/EmptyState';
import type { TaskStatus, TaskSummary, WaitingReason } from '../../api/tasks';
import { isStaleWaiting, idleLabel, needsUser } from '../../api/tasks';
import { SessionPreview } from './SessionPreview';
import { diffStatLabel } from '../../util/worktree';
import { isAliveStatus } from '../../util/taskStatus';
import './tasks.css';

const STATUS_TONE: Record<TaskStatus, 'success' | 'warn' | 'danger' | 'neutral' | 'accent'> = {
  running: 'accent',
  completed: 'success',
  killed: 'warn',
  error: 'danger',
  terminated: 'warn',
  unknown: 'neutral',
  'waiting-for-input': 'warn',
  parked: 'neutral',
};

const STATUS_LABEL: Record<TaskStatus, string> = {
  running: 'running',
  completed: 'done',
  killed: 'killed',
  error: 'error',
  terminated: 'interrupted',
  unknown: 'unknown',
  'waiting-for-input': 'waiting',
  parked: 'parked',
};

const WAITING_HEADING: Record<WaitingReason, string> = {
  question: 'Question waiting',
  trust_dialog: 'Folder-trust dialog',
  undelivered: 'Prompt not delivered',
  idle: 'Turn ended',
};

/** Heading for a waiting row's strip. Stale outranks the reason, as before. */
function waitingHeading(t: TaskSummary): string {
  if (isStaleWaiting(t)) return 'Needs attention';
  return t.waiting_reason ? WAITING_HEADING[t.waiting_reason] : 'Waiting for input';
}

const isIdle = (t: TaskSummary) => t.status === 'waiting-for-input' && !needsUser(t);

/** The status pill, plus a named pill when the agent is blocked on a question. */
function StatusPills({ task: t }: { task: TaskSummary }) {
  if (isIdle(t)) {
    return <Pill tone="neutral" mono title="The turn ended and no question was detected.">idle</Pill>;
  }
  return (
    <>
      <Pill tone={STATUS_TONE[t.status]} mono>{STATUS_LABEL[t.status]}</Pill>
      {t.waiting_reason === 'question' && (
        <Pill tone="warn" mono title="The agent is blocked on a prompt. Open the task to answer it.">question</Pill>
      )}
      {liveAuth(t) && <ProviderAuthBadge auth={liveAuth(t)!} />}
    </>
  );
}

/** A waiting row's strip: why it is parked and for how long. */
function WaitingStrip({ task: t }: { task: TaskSummary }) {
  return (
    <div class={`tl-row-prompt ${isStaleWaiting(t) ? 'tl-row-prompt-stale' : ''} ${isIdle(t) ? 'tl-row-prompt-idle' : ''}`}>
      <span class="tl-row-prompt-label">{waitingHeading(t)}</span>
      <span class="tl-row-prompt-text">
        {isIdle(t) && 'no question detected · '}idle {idleLabel(t)}
      </span>
    </div>
  );
}

/** How many waiting tasks need a person, against how many merely went quiet. */
function WaitingSummary({ needsYou, idle }: { needsYou: number; idle: number }) {
  if (needsYou + idle === 0) return null;
  return (
    <div class="tl-waiting-summary muted" role="status">
      <span class={needsYou > 0 ? 'tl-waiting-summary-needs' : ''}>
        {needsYou} need{needsYou === 1 ? 's' : ''} you
      </span>
      {' · '}
      <span title="The turn ended and no question was detected. The agent may still have asked something in plain text.">
        {idle} idle
      </span>
    </div>
  );
}

function timeAgo(ts: number | null): string {
  if (!ts) return '—';
  const sec = Math.floor(Date.now() / 1000 - ts);
  if (sec < 5) return 'just now';
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h`;
  return `${Math.floor(sec / 86400)}d`;
}

export function TaskList() {
  const isMobile = useIsMobile();
  useEffect(() => {
    startTaskPolling(10000);
    return () => stopTaskPolling();
  }, []);

  const list = filteredTasks.value;
  const counts = taskCounts.value;
  const activeId = selectedTaskId.value;

  // Deep links (palette, /tasks/<id>) select a task whose row may sit far
  // below the fold. Without a scroll, the user sees an unchanged list and
  // wonders if the click registered. Scroll the active row into view, but
  // only when activeId actually changes — re-running on every render would
  // fight the user's manual scrolling.
  const listRef = useRef<HTMLUListElement | null>(null);
  useEffect(() => {
    if (!activeId || !listRef.current) return;
    const el = listRef.current.querySelector<HTMLElement>(`[data-task-id="${CSS.escape(activeId)}"]`);
    if (!el) return;
    el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [activeId]);
  const userChoice = taskStatusFilter.value;
  const effective = taskStatusFilterEffective.value;
  // We auto-relaxed if user picked 'running' but there are none.
  const autoRelaxed = userChoice === 'running' && effective === 'all';
  const pastCount = counts.completed + counts.error;

  function onRowClick(t: TaskSummary) {
    // URL is the source of truth so a reload restores the same selection
    // (and the TerminalPane re-attaches automatically). TasksRoute mirrors
    // currentPath → selectedTaskId; we keep selectTask here as a belt-and-
    // suspenders sync for the immediate render frame.
    navigate(`/tasks/${t.task_id}`);
    selectTask(t.task_id);
    if (isMobile) sheetOpen.value = 'task-detail';
  }

  return (
    <section class="tl">
      <div class="tl-toolbar">
        <div class="tl-seg" role="tablist" aria-label="Filter by status">
          <button
            type="button"
            role="tab"
            aria-selected={userChoice === 'running'}
            class={`tl-seg-item ${userChoice === 'running' ? 'tl-seg-item-active' : ''}`}
            onClick={() => (taskStatusFilter.value = 'running')}
            title="Show only tasks whose tmux session is alive"
          >
            Running <span class="tl-seg-count">{counts.running}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={userChoice === 'all'}
            class={`tl-seg-item ${userChoice === 'all' ? 'tl-seg-item-active' : ''}`}
            onClick={() => (taskStatusFilter.value = 'all')}
            title="Show running + past (completed, killed, errored, interrupted by a restart)"
          >
            All <span class="tl-seg-count">{counts.all}</span>
          </button>
        </div>
        <Input
          fullWidth
          placeholder="Filter…"
          value={taskFilter.value}
          onInput={(e) => (taskFilter.value = (e.target as HTMLInputElement).value)}
          aria-label="Filter tasks by text"
        />
      </div>
      <WaitingSummary needsYou={counts.needsYou} idle={counts.idle} />
      {autoRelaxed && (
        <div class="tl-relaxed muted" role="status">
          No running tasks — showing all {pastCount} past task{pastCount === 1 ? '' : 's'}.
        </div>
      )}

      {tasksError.value && (
        <div class="tl-error" role="alert">
          {tasksError.value}
        </div>
      )}

      {list.length === 0 ? (
        tasksLoading.value && tasks.value.length === 0 ? (
          <div class="tl-skeleton" aria-busy="true">
            {Array.from({ length: 4 }, (_, i) => (
              <div key={i} class="tl-skeleton-row" />
            ))}
          </div>
        ) : (
          <EmptyState
            icon={<Icon name="tasks" size={24} />}
            title={taskFilter.value ? 'No matches' : 'No tasks yet'}
            description={
              taskFilter.value
                ? 'Try clearing the filter or searching for something else.'
                : 'Create a task to run a coding agent in a tmux session.'
            }
          />
        )
      ) : (
        <ul class="tl-list" role="list" ref={listRef}>
          {list.map((t) => (
            <li key={t.task_id} data-task-id={t.task_id}>
              <button
                class={`tl-row ${activeId === t.task_id ? 'tl-row-active' : ''} ${needsUser(t) ? 'tl-row-waiting' : ''} ${isStaleWaiting(t) ? 'tl-row-stale' : ''}`}
                onClick={() => onRowClick(t)}
                aria-current={activeId === t.task_id ? 'true' : undefined}
              >
                <div class="tl-row-head">
                  <div class="tl-row-status-container">
                    <StatusPills task={t} />
                    {isStaleWaiting(t) && (
                      <Pill tone="danger" mono>stale</Pill>
                    )}
                    {t.stalled_at_trust_dialog && (
                      <Pill
                        tone="danger"
                        mono
                        title="Parked on Claude Code's folder-trust dialog — it never received its prompt. Open the task and answer the dialog, then re-send the prompt."
                      >
                        trust dialog
                      </Pill>
                    )}
                    {t.prompt_delivered === false && !t.stalled_at_trust_dialog && (
                      <Pill
                        tone="danger"
                        mono
                        title="Its prompt was never submitted — it is sitting unsent in the input box. Open the task and press Enter, or re-send the prompt."
                      >
                        prompt unsent
                      </Pill>
                    )}
                    {t.parent_task_id && (
                      <Pill tone="neutral" mono>sub-agent</Pill>
                    )}
                    {needsUser(t) && (
                      <span class="tl-waiting-indicator" title="Task is waiting for user input">
                        ⏳
                      </span>
                    )}
                  </div>
                  <span class="tl-row-title">{t.name || t.prompt || '(unnamed)'}</span>
                  <span class="tl-row-age" title={t.created_at ? new Date(t.created_at * 1000).toISOString() : ''}>
                    {timeAgo(t.created_at)}
                  </span>
                </div>
                {t.name && t.prompt && <div class="tl-row-sub muted">{t.prompt}</div>}
                {t.status === 'waiting-for-input' && <WaitingStrip task={t} />}
                <div class="tl-row-meta muted">
                  <span class="mono">{t.task_id.slice(0, 18)}</span>
                  {t.parent_task_id && (
                    <span title={`Spawned by task ${t.parent_task_id}`}> · ↳ from {t.parent_task_id.slice(0, 12)}</span>
                  )}
                  {t.source && <span> · {t.source}</span>}
                  {t.kind && t.kind !== 'claude' && <span> · {t.kind}</span>}
                  {(t.memory_injected?.length ?? 0) > 0 && (
                    <span> · {t.memory_injected!.length} mem</span>
                  )}
                  {t.worktree?.branch && (
                    <span
                      class="tl-row-branch"
                      title={t.worktree.removed
                        ? 'Isolated worktree — removed; the branch is kept'
                        : 'Runs in its own git worktree on this branch'}
                    >
                      {' '}· <span class="mono">⎇ {t.worktree.branch}</span>
                      {t.worktree.stat && t.worktree.stat.files_changed > 0 && (
                        <> · {diffStatLabel(t.worktree.stat)}</>
                      )}
                    </span>
                  )}
                </div>
                <SessionPreview taskId={t.task_id} alive={isAliveStatus(t.status)} />
              </button>
            </li>
          ))}
        </ul>
      )}

      {tasksLastFetch.value && (
        <div class="tl-foot muted">
          Updated {Math.round((Date.now() - tasksLastFetch.value) / 1000)}s ago · polls every 10s
        </div>
      )}
    </section>
  );
}

