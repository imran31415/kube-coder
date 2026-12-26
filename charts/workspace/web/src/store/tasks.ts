import { signal, computed } from '@preact/signals';
import {
  subscribeEvents,
  eventStreamConnected,
  type DashboardEvent,
} from '../api/events';
import {
  listTasks,
  getTask,
  createTask as apiCreateTask,
  killTask as apiKillTask,
  renameTask as apiRenameTask,
  resumeTask as apiResumeTask,
  continueTask as apiContinueTask,
  sendMessage as apiSendMessage,
  needsUser,
  type TaskSummary,
  type TaskDetail,
  type CreateTaskInput,
} from '../api/tasks';
import { pushToast } from './ui';
import { navigate } from './router';
import { announceTaskAuth } from './providerAuth';
import { ApiError } from '../api/client';
import { rememberLastSession } from './lastSession';
import { isAliveStatus, isFailedStatus } from '../util/taskStatus';

export const tasks = signal<TaskSummary[]>([]);
export const tasksLoading = signal(false);
export const tasksError = signal<string | null>(null);
export const tasksLastFetch = signal<number | null>(null);

export const selectedTaskId = signal<string | null>(null);
export const selectedTask = signal<TaskDetail | null>(null);
export const selectedTaskLoading = signal(false);

export const taskFilter = signal('');

/** Status filter: 'running' shows only live tasks; 'all' shows everything. */
export type TaskStatusFilter = 'running' | 'all';
export const taskStatusFilter = signal<TaskStatusFilter>('running');

export const filteredTasks = computed(() => {
  const needle = taskFilter.value.trim().toLowerCase();
  // Auto-relax: if user picked 'running' but there are none, fall back to 'all'
  // so the list isn't empty just because every task happens to be finished.
  const runningCount = tasks.value.filter((t) => isAliveStatus(t.status)).length;
  const effectiveStatus =
    taskStatusFilter.value === 'running' && runningCount === 0 ? 'all' : taskStatusFilter.value;

  let list = tasks.value;
  if (effectiveStatus === 'running') {
    list = list.filter((t) => isAliveStatus(t.status));
  }
  if (needle) {
    list = list.filter((t) => {
      const hay = `${t.task_id} ${t.name ?? ''} ${t.prompt} ${t.source ?? ''} ${t.status}`.toLowerCase();
      return hay.includes(needle);
    });
  }
  return list;
});

/** True when the 'running' filter is currently being applied (after auto-relax). */
export const taskStatusFilterEffective = computed<TaskStatusFilter>(() => {
  const runningCount = tasks.value.filter((t) => isAliveStatus(t.status)).length;
  return taskStatusFilter.value === 'running' && runningCount === 0 ? 'all' : taskStatusFilter.value;
});

export const taskCounts = computed(() => {
  const counts = { all: tasks.value.length, running: 0, completed: 0, error: 0, needsYou: 0, idle: 0 };
  for (const t of tasks.value) {
    if (needsUser(t)) counts.needsYou++;
    else if (t.status === 'waiting-for-input') counts.idle++;
    if (isAliveStatus(t.status)) counts.running++;
    else if (t.status === 'completed') counts.completed++;
    // A restart-wiped task (#792) counts with the failures, never with the
    // completions — the whole point of the status is that it is not a result.
    else if (isFailedStatus(t.status)) counts.error++;
  }
  return counts;
});

let inFlight: Promise<void> | null = null;

export async function refreshTasks(): Promise<void> {
  if (inFlight) return inFlight;
  tasksLoading.value = true;
  inFlight = (async () => {
    try {
      const list = await listTasks();
      tasks.value = list;
      tasksError.value = null;
      // One toast per provider, however many Builds it refused (#1142).
      announceTaskAuth(list);
      tasksLastFetch.value = Date.now();
    } catch (err) {
      tasksError.value = err instanceof Error ? err.message : String(err);
    } finally {
      tasksLoading.value = false;
      inFlight = null;
    }
  })();
  return inFlight;
}

// Tracks the most recently requested task id so a slow in-flight response
// for an earlier selection (or a poll tick) doesn't clobber a fresher one.
// Without this guard, rapidly switching between tasks would race the GETs
// and the detail pane could revert to an older task's data mid-render.
let _selectedLoadToken = 0;

export async function loadSelectedTask(id: string): Promise<void> {
  const token = ++_selectedLoadToken;
  selectedTaskLoading.value = true;
  try {
    const t = await getTask(id);
    if (token !== _selectedLoadToken) return;
    selectedTask.value = t;
  } catch (err) {
    if (token !== _selectedLoadToken) return;
    pushToast(
      err instanceof Error ? err.message : 'Failed to load task',
      { kind: 'danger' },
    );
  } finally {
    if (token === _selectedLoadToken) selectedTaskLoading.value = false;
  }
}

export function selectTask(id: string | null) {
  selectedTaskId.value = id;
  if (id) {
    // Remember the last-open task so a later bare /tasks visit (returning to
    // the app, clicking the Build tab) can reopen it — see store/lastSession.ts.
    rememberLastSession('build', id);
    void loadSelectedTask(id);
  } else {
    selectedTask.value = null;
  }
}

export async function createTask(
  input: CreateTaskInput,
  opts: { onError?: (message: string) => void } = {},
): Promise<TaskDetail | null> {
  try {
    const t = await apiCreateTask(input);
    pushToast('Task created', { kind: 'success' });
    await refreshTasks();
    selectTask(t.task_id);
    return t;
  } catch (err) {
    const message = err instanceof ApiError ? err.message : `Failed to create task: ${err}`;
    pushToast(message, { kind: 'danger' });
    // The server's own words ("… is not inside a git repository", "worktree
    // limit reached …") are more useful next to the form than a generic line.
    opts.onError?.(message);
    return null;
  }
}

export async function killTask(id: string): Promise<void> {
  try {
    await apiKillTask(id);
    pushToast('Task killed', { kind: 'warn' });
    await refreshTasks();
    if (selectedTaskId.value === id) await loadSelectedTask(id);
  } catch (err) {
    pushToast(err instanceof Error ? err.message : 'Kill failed', { kind: 'danger' });
  }
}

/** Reopen a parked Build's session (#928). True when it is running again. */
export async function resumeTask(id: string): Promise<boolean> {
  try {
    await apiResumeTask(id);
    pushToast('Session resumed', { kind: 'success' });
    await refreshTasks();
    if (selectedTaskId.value === id) await loadSelectedTask(id);
    return true;
  } catch (err) {
    pushToast(err instanceof Error ? err.message : 'Resume failed', { kind: 'danger' });
    return false;
  }
}

/**
 * What a Continue click produced (#957): the new Build's id; or the one short
 * sentence to show next to the button; or, when someone already continued
 * it, the Build that did, so the caller can open that instead.
 */
export interface ContinueResult {
  newId?: string;
  error?: string;
  existingId?: string;
}

/** Pick up a Build a restart stopped (#957). Never throws. */
export async function continueTask(id: string): Promise<ContinueResult> {
  try {
    const created = await apiContinueTask(id);
    pushToast('Continuing in a new build', { kind: 'success' });
    void refreshTasks();
    return { newId: created.task_id };
  } catch (err) {
    if (!(err instanceof ApiError)) {
      return { error: "Couldn't reach the workspace. Try again." };
    }
    const body = err.body as { code?: string; task_id?: string } | null;
    if (body?.code === 'already_continued' && body.task_id) {
      return { existingId: body.task_id };
    }
    // The server's ERRORS map already wrote one short sentence for people.
    return { error: err.message || "Couldn't start the new build. Try again." };
  }
}

export async function renameTask(id: string, name: string): Promise<void> {
  try {
    await apiRenameTask(id, name);
    pushToast('Renamed', { kind: 'success' });
    await refreshTasks();
    if (selectedTaskId.value === id) await loadSelectedTask(id);
  } catch (err) {
    pushToast(err instanceof Error ? err.message : 'Rename failed', { kind: 'danger' });
  }
}

/**
 * Run a refused Build's task again as a new Build (#1142): the same prompt
 * and assistant, in the same folder, or the same worktree for an isolated one
 * (placed as the server's own continue places it). A live one is ended first:
 * it sits on a sign-in menu where typing "continue" would pick an option, and
 * the new Build takes over its worktree.
 */
export async function retryAsNewBuild(t: TaskDetail): Promise<void> {
  try {
    if (isAliveStatus(t.status)) await apiKillTask(t.task_id);
    const input: CreateTaskInput = { prompt: t.original_prompt || t.prompt };
    const wt = t.worktree;
    if (wt?.slug && wt.source_workdir) {
      input.workdir = wt.source_workdir;
      input.isolate = true;
      input.worktree_slug = wt.slug;
    } else if (t.workdir) {
      input.workdir = t.workdir;
    }
    if (t.assistant) input.assistant = t.assistant;
    const next = await apiCreateTask(input);
    pushToast('Started it again as a new build', { kind: 'success' });
    await refreshTasks();
    navigate(`/tasks/${encodeURIComponent(next.task_id)}`);
  } catch (err) {
    pushToast(err instanceof Error ? err.message : "Couldn't start the new build", { kind: 'danger' });
  }
}

export async function sendFollowup(id: string, prompt: string): Promise<void> {
  try {
    await apiSendMessage(id, prompt);
    pushToast('Message sent', { kind: 'success' });
    if (selectedTaskId.value === id) await loadSelectedTask(id);
  } catch (err) {
    pushToast(err instanceof Error ? err.message : 'Send failed', { kind: 'danger' });
  }
}

/** Paste text into the live session's input box WITHOUT submitting it, so the
 *  user can review and send themselves. Backs the "Paste from clipboard"
 *  action on the Session tab (mobile users can't paste into the ttyd iframe). */
export async function pasteToSession(id: string, text: string): Promise<void> {
  try {
    await apiSendMessage(id, text, false);
    pushToast('Pasted into session — review and press Enter to send', { kind: 'success' });
  } catch (err) {
    pushToast(err instanceof Error ? err.message : 'Paste failed', { kind: 'danger' });
  }
}

// Real-time updates via the /api/events SSE stream (issue #93), with the
// interval below kept as a safety-net fallback. When the stream is connected,
// task.created / task.status events drive refreshes and the timer mostly
// no-ops; when it's down, the timer polls at the normal cadence so the UI
// still updates. A burst of events is coalesced into one refresh.
let pollHandle: ReturnType<typeof setInterval> | null = null;
let visibilityHandler: (() => void) | null = null;
let eventUnsub: (() => void) | null = null;
let eventRefreshTimer: ReturnType<typeof setTimeout> | null = null;
// Once connected, the timer only refreshes if we haven't fetched in this long.
const FALLBACK_REFRESH_MS = 45000;

function onDashboardEvent(ev: DashboardEvent) {
  if (ev.type !== 'task.created' && ev.type !== 'task.status') return;
  // Coalesce bursts (e.g. several tasks finishing at once) into one refresh.
  if (eventRefreshTimer != null) return;
  eventRefreshTimer = setTimeout(() => {
    eventRefreshTimer = null;
    void refreshTasks();
    const sel = selectedTaskId.value;
    const evId = typeof ev.data?.task_id === 'string' ? ev.data.task_id : undefined;
    // Reload the open task if it's the one that changed (or on a new task).
    if (sel && (evId === undefined || evId === sel)) void loadSelectedTask(sel);
  }, 200);
}

export function startTaskPolling(intervalMs = 10000) {
  refreshTasks();
  if (!eventUnsub) eventUnsub = subscribeEvents(onDashboardEvent);
  if (pollHandle) clearInterval(pollHandle);
  // Skip ticks while the tab is hidden — mobile users especially shouldn't
  // pay the network/battery cost for refreshes they aren't looking at. On
  // visibilitychange back to visible, fire one immediate refresh so the UI
  // is current the instant they look at it again, then resume the normal
  // interval.
  pollHandle = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    // When SSE is live, events do the work — only refresh as a slow safety net.
    if (
      eventStreamConnected.value &&
      Date.now() - (tasksLastFetch.value || 0) < FALLBACK_REFRESH_MS
    ) {
      return;
    }
    void refreshTasks();
    if (selectedTaskId.value) void loadSelectedTask(selectedTaskId.value);
  }, intervalMs);
  if (typeof document !== 'undefined') {
    if (visibilityHandler) document.removeEventListener('visibilitychange', visibilityHandler);
    visibilityHandler = () => {
      if (!document.hidden) {
        void refreshTasks();
        if (selectedTaskId.value) void loadSelectedTask(selectedTaskId.value);
      }
    };
    document.addEventListener('visibilitychange', visibilityHandler);
  }
}
export function stopTaskPolling() {
  if (pollHandle) clearInterval(pollHandle);
  pollHandle = null;
  if (eventUnsub) {
    eventUnsub();
    eventUnsub = null;
  }
  if (eventRefreshTimer != null) {
    clearTimeout(eventRefreshTimer);
    eventRefreshTimer = null;
  }
  if (visibilityHandler && typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', visibilityHandler);
    visibilityHandler = null;
  }
}
