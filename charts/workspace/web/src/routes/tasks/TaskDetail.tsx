import { ContextGauge } from '../../components/ContextGauge';
import type { ContextGauge as ContextGaugeData } from '../../api/contextGauge';
import { useEffect, useRef, useState } from 'preact/hooks';
import './detail.css';
import type { TaskDetail as TaskDetailType } from '../../api/tasks';
import { getTaskMemory } from '../../api/tasks';
import { MemoriesUsed } from '../../components/MemoriesUsed';
import { PopoverMenu, PopoverItem, PopoverSection, PopoverDivider } from '../../components/PopoverMenu';
import { drawerOpen, previewFullscreen } from '../../store/ui';
import { getSessionSignals } from './sessionSignals';
import { readClipboard, uploadTaskImage } from './imageAttach';
import { pushUploadError } from '../../store/uploadErrors';
import {
  openTerminalInNewTab,
  toggleScrollMode,
  triggerReattach,
  uploadFileToTask,
} from './sessionActions';
import {
  selectedTask,
  selectedTaskLoading,
  killTask,
  renameTask,
  resumeTask,
  pasteToSession,
  retryAsNewBuild,
  sendFollowup,
} from '../../store/tasks';
import { ProviderAuthCard } from '../../components/ProviderAuthCard';
import { pushToast } from '../../store/ui';
import { listSubagents } from '../../api/subagents';
import { Icon } from '../../components/Icon';
import { TerminalPane } from './TerminalPane';
import { SubagentsTab } from './SubagentsTab';
import { MessageChat } from './MessageChat';
import { ChangesTab } from './ChangesTab';
import { currentPath, navigate, pathSuffix, routeHref } from '../../store/router';
import { useContinue } from './useContinue';
import { EmptyState } from '../../components/primitives/EmptyState';
import { ConfirmDialog, PromptDialog } from '../../components/ConfirmDialog';
import { MutatorOnly } from '../../components/MutatorOnly';
import type { TaskStatus } from '../../api/tasks';
import { isAliveStatus, isParkedStatus } from '../../util/taskStatus';
import { Button } from '../../components/primitives/Button';
import { writeClipboard } from '../../util/clipboard';

// STATUS_TONE / STATUS_PILL_LABEL / STATUS_HELP previously drove the
// task header's status pill. The header was retired when the bars were
// consolidated into TaskBar; status is now communicated by the colored
// dot at the left of the bar (see TaskBar's td-bar-dot rules). Keeping
// TAB_HELP / TAB_LABELS only since those still feed the tab buttons.

type DetailTab = 'terminal' | 'preview' | 'message' | 'changes' | 'info' | 'subagents';
// The "terminal" id is historical — what the user sees is "Session", which is
// the live attach to the task's tmux/Claude session. terminal-entry.sh falls
// back to the most-recent claude-* session when the pending file is missing,
// so the tab always lands the user inside their build.
const TAB_LABELS: Record<DetailTab, string> = {
  terminal: 'Session',
  preview: 'Preview',
  message: 'Send message',
  changes: 'Changes',
  info: 'Info',
  subagents: 'Subagents',
};
const TAB_HELP: Record<DetailTab, string> = {
  terminal: 'Live Claude/OpenCode session — attach and type as if you were SSH\'d into the pod.',
  preview: 'Side-by-side session + app preview — in-app iframe or in-pod browser (noVNC).',
  message: 'Chat-style composer that mirrors the session in a friendly UI.',
  changes: 'This Build\'s isolated worktree: its branch, what it changed, and how to get the work out.',
  info: 'Metadata, prompt, timestamps, and injected memory.',
  subagents: 'Sub-tasks spawned by Claude\'s Agent / Task tool.',
};

/** `/tasks/<id>/changes` opens straight onto the Changes tab — the link the
 *  Board review card follows (#701). */
function requestedTab(): string {
  return pathSuffix(currentPath.value).split('/')[1] ?? '';
}

export function TaskDetail({ onClose }: { onClose?: () => void }) {
  const t = selectedTask.value;
  const isLive = isAliveStatus(t?.status);
  // Default tab depends on whether the task is alive — past tasks default to
  // Info because there's no tmux session to attach a terminal to.
  const [tab, setTab] = useState<DetailTab>(isLive ? 'terminal' : 'info');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [subagentsCount, setSubagentsCount] = useState<number>(0);
  const [confirmKill, setConfirmKill] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const cont = useContinue();
  // (headerCollapsed state removed — the prior collapsible header was
  // retired in the bar-consolidation pass; TaskBar is now always
  // visible and carries everything.)

  // When the selected task CHANGES, snap to a sensible default tab:
  //   - live (running)  → Terminal (the user wants to watch it work)
  //   - finished        → Info (interactive tabs are hidden anyway)
  // When only the status flips on the SAME task (running → completed), bump
  // the user off interactive tabs since the tmux session is gone.
  useEffect(() => {
    if (!t) return;
    if (t.worktree && requestedTab() === 'changes') {
      setTab('changes');
      return;
    }
    setTab(isAliveStatus(t.status) ? 'terminal' : 'info');
    // Reset only on task-id change so user keystrokes inside the same task
    // (status flips, etc.) don't yank them off the tab they're reading.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [t?.task_id]);

  // Following a /changes link to the Build that is already open does not
  // change the task id, so the effect above would not re-run.
  const path = currentPath.value;
  useEffect(() => {
    if (t?.worktree && requestedTab() === 'changes') setTab('changes');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);

  useEffect(() => {
    if (!t) return;
    const live = isAliveStatus(t.status);
    if (!live && (tab === 'terminal' || tab === 'preview' || tab === 'message')) {
      setTab('info');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [t?.status]);

  // Poll subagents count so we can hide the tab when empty.
  const taskId = t && typeof t.task_id === 'string' ? t.task_id : undefined;
  useEffect(() => {
    let cancelled = false;
    async function tick() {
      try {
        const r = await listSubagents(taskId);
        if (cancelled) return;
        setSubagentsCount(r.subagents.length);
      } catch {
        if (cancelled) return;
        setSubagentsCount(0);
      }
    }
    if (!t) {
      setSubagentsCount(0);
      return;
    }
    void tick();
    const id = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      void tick();
    }, 20000);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [t?.task_id, taskId]);

  // If user is on the Subagents tab and the count drops to zero, kick them
  // back to Terminal so they don't see an empty/hidden tab content.
  useEffect(() => {
    if (tab === 'subagents' && subagentsCount === 0) setTab('terminal');
  }, [tab, subagentsCount]);

  if (!t) {
    if (selectedTaskLoading.value) {
      return <div class="td-empty muted">Loading…</div>;
    }
    return (
      <EmptyState
        icon={<Icon name="tasks" size={24} />}
        title="Select a task"
        description="Pick a task from the list to see its live output, attach a terminal, or send a follow-up."
      />
    );
  }

  function onKill() {
    setConfirmKill(true);
  }
  async function confirmKillNow() {
    setConfirmKill(false);
    setBusy(true);
    if (t) await killTask(t.task_id);
    setBusy(false);
  }
  async function onResume() {
    if (!t) return;
    setBusy(true);
    const ok = await resumeTask(t.task_id);
    setBusy(false);
    if (ok) setTab('terminal');
  }
  function onRename() {
    setRenameOpen(true);
  }
  async function confirmRename(name: string) {
    setRenameOpen(false);
    if (!t || !name) return;
    setBusy(true);
    await renameTask(t.task_id, name);
    setBusy(false);
  }
  async function onPaste() {
    if (!t) return;
    // Read text AND images — a copied screenshot is image-only, so the old
    // readText()-only path silently swallowed it (issue #179 gap).
    const { text, images } = await readClipboard();
    const trimmed = text.trim();
    if (!images.length && !trimmed) {
      pushToast('Clipboard is empty.', { kind: 'info' });
      return;
    }
    const s = getSessionSignals(t.task_id);
    if (tab === 'message') {
      // Route into the Send-message composer for review before sending: text
      // into the box, images into the attach flow (upload → chip).
      if (trimmed) {
        const prev = s.pasteRequest.value;
        s.pasteRequest.value = { text, nonce: (prev?.nonce ?? 0) + 1 };
      }
      if (images.length) {
        const prev = s.imagePasteRequest.value;
        s.imagePasteRequest.value = { files: images, nonce: (prev?.nonce ?? 0) + 1 };
      }
      pushToast(
        images.length ? 'Added to the message box.' : 'Pasted into the message box.',
        { kind: 'success' },
      );
    } else {
      // Session/Preview tab — paste straight into the live tmux input (no Enter).
      // Images can't ride the tmux buffer, so upload them and paste their saved
      // paths, which Claude Code reads (same trick the composer uses on send).
      if (images.length) await pasteImagesToSession(t.task_id, images);
      if (trimmed) await pasteToSession(t.task_id, text);
    }
  }

  // Upload clipboard images and paste their absolute paths into the live
  // session so Claude Code can read them from the terminal prompt.
  async function pasteImagesToSession(taskId: string, images: File[]) {
    try {
      const paths: string[] = [];
      for (const img of images) paths.push(await uploadTaskImage(taskId, img));
      await pasteToSession(taskId, paths.join('\n'));
    } catch (err) {
      pushUploadError(err, 'Image upload failed');
    }
  }
  async function onCopyLink() {
    if (!t) return;
    // Deep-link path — TasksRoute parses /tasks/<id> on load and re-attaches
    // the terminal automatically. Drops the old `?id=` query form that nothing
    // parsed (see planning doc, frontend obs. #2).
    const url = `${window.location.origin}/tasks/${encodeURIComponent(t.task_id)}`;
    try {
      await writeClipboard(url);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      pushToast(`Couldn't copy the link — ${url}`, { kind: 'warn' });
    }
  }

  // For finished tasks (completed/killed/error/terminated/unknown) the tmux session is
  // gone — hide the interactive tabs so the user doesn't try to attach.
  const visibleTabs: DetailTab[] = isLive
    ? ['terminal', 'preview', 'message', 'info']
    : ['info'];
  // An isolated Build's changes are worth reading live AND after it ends.
  if (t.worktree) visibleTabs.splice(visibleTabs.indexOf('info'), 0, 'changes');
  if (subagentsCount > 0) visibleTabs.push('subagents');

  const FINISHED_BANNER: Partial<Record<TaskStatus, { tone: 'success' | 'warn' | 'danger' | 'neutral'; title: string; body: string }>> = {
    completed: {
      tone: 'success',
      title: 'Completed',
      body: 'This task finished cleanly. The tmux session has been reaped, so you can no longer attach a terminal or send follow-up messages. Output and subagent history are preserved below.',
    },
    killed: {
      tone: 'warn',
      title: 'Killed',
      body: 'This task was stopped via the dashboard. The tmux session is no longer running. Output and subagent history are preserved below.',
    },
    error: {
      tone: 'danger',
      title: 'Errored',
      body: 'This task exited with an error. Check the Subagents tab and output history for context.',
    },
    // Not a result, but nothing is lost: Continue (#957) starts a new Build
    // in the same folder with the task, its progress note and git state.
    terminated: {
      tone: 'warn',
      title: 'Stopped by a restart',
      body: t.continued_by
        ? 'This build was continued.'
        : 'The workspace restarted before this build finished. Its work so far is kept.',
    },
    parked: {
      tone: 'neutral',
      title: 'Parked — session closed while idle',
      body: t.parked_reason === 'question'
        ? 'It sat waiting on your answer for a long time, so its session was closed to free memory. Nothing is lost: the transcript, worktree and history are kept. Resume reopens the same Claude session here, with the question still in it.'
        : 'It finished its turn and sat idle, so its session was closed to free memory. Nothing is lost: the transcript, worktree and history are kept. Resume reopens the same Claude session here.',
    },
    unknown: {
      tone: 'neutral',
      title: 'Status unknown',
      body: 'Could not determine the task status. The tmux session may have been lost.',
    },
  };
  const banner = !isLive ? FINISHED_BANNER[t.status] : undefined;

  const isSessionTab = tab === 'terminal' || tab === 'preview';
  return (
    <article class="td">
      <TaskBar
        task={t}
        tab={tab}
        setTab={setTab}
        visibleTabs={visibleTabs}
        subagentsCount={subagentsCount}
        isLive={isLive}
        isSessionTab={isSessionTab}
        copied={copied}
        busy={busy}
        onCopyLink={onCopyLink}
        onPaste={onPaste}
        onRename={onRename}
        onKill={onKill}
        onClose={onClose}
      />

      <div class="td-body" role="tabpanel">
        {t.auth_required && (
          // Its provider refused it (#1142). Retry nudges the same session;
          // a finished Build continues as a new one with the same task.
          <ProviderAuthCard
            auth={t.auth_required}
            // A live Build is nudged in place, unless it sits on a sign-in
            // menu: typing "continue" there picks an option (Codex's starts a
            // browser login). Then, or once it ended, it runs again anew.
            retryLabel={isLive && !t.auth_required.login_screen ? 'Continue build' : 'Retry as a new build'}
            onRetry={isLive && !t.auth_required.login_screen
              ? () => sendFollowup(t.task_id, 'continue')
              : () => retryAsNewBuild(t)}
          />
        )}
        {banner && (
          <div class={`td-banner td-banner-${banner.tone}`} role="status">
            <strong>{banner.title}</strong>
            <span>{banner.body}</span>
            {typeof t.error === 'string' && t.error && (
              <span class="td-banner-reason">Reason: {t.error}</span>
            )}
            {isParkedStatus(t.status) && (
              <MutatorOnly>
                <div class="td-banner-actions">
                  <Button variant="primary" size="sm" disabled={busy} onClick={() => void onResume()}>
                    Resume session
                  </Button>
                </div>
              </MutatorOnly>
            )}
            {t.continued_by ? (
              <div class="td-banner-actions">
                <Button size="sm" onClick={() => navigate(`/tasks/${encodeURIComponent(t.continued_by!)}`)}>
                  Open new build
                </Button>
              </div>
            ) : t.can_continue && (
              <MutatorOnly>
                <div class="td-banner-actions">
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={cont.isBusy(t.task_id)}
                    onClick={() => void cont.run(t.task_id)}
                  >
                    {cont.isBusy(t.task_id) ? 'Continuing…' : cont.errorFor(t.task_id) ? 'Try again' : 'Continue'}
                  </Button>
                </div>
                {cont.errorFor(t.task_id) && (
                  <p class="td-banner-error" role="alert">{cont.errorFor(t.task_id)}</p>
                )}
              </MutatorOnly>
            )}
          </div>
        )}
        {tab === 'terminal' && <TerminalPane taskId={t.task_id} />}
        {tab === 'preview' && (
          <TerminalPane taskId={t.task_id} withVnc defaultPort={t.worktree?.port ?? null} />
        )}
        {tab === 'message' && <MessageChat taskId={t.task_id} status={t.status} taskName={t.name} />}
        {tab === 'changes' && t.worktree && <ChangesTab taskId={t.task_id} live={isLive} />}
        {tab === 'info' && (
          <dl class="td-info">
            {t.continued_from && (
              <>
                <dt title="The build a restart stopped, which this one picks up">Continues</dt>
                <dd><TaskLink id={t.continued_from} label="the interrupted build" /></dd>
              </>
            )}
            {(t.original_prompt || t.prompt) && (
              <>
                <dt>Prompt</dt>
                <dd>{t.original_prompt || t.prompt}</dd>
              </>
            )}
            {t.created_at && (
              <>
                <dt>Created</dt>
                <dd>{new Date(t.created_at * 1000).toLocaleString()}</dd>
              </>
            )}
            {t.finished_at && (
              <>
                <dt>Finished</dt>
                <dd>{new Date(t.finished_at * 1000).toLocaleString()}</dd>
              </>
            )}
            {t.workdir && (
              <>
                <dt>Working directory</dt>
                <dd class="mono">{t.workdir}</dd>
              </>
            )}
            {t.worktree && (
              <>
                <dt title="This Build runs in its own git worktree (#701)">Branch</dt>
                <dd class="mono">
                  {t.worktree.branch}
                  {t.worktree.removed && <span class="muted"> (worktree removed, branch kept)</span>}
                </dd>
                {t.worktree.port && (
                  <>
                    <dt title="The port this Build's dev server should bind ($PORT)">Port</dt>
                    <dd class="mono">{t.worktree.port}</dd>
                  </>
                )}
              </>
            )}
            {t.tmux_session && (
              <>
                <dt title="Attach via `tmux attach -t <name>` inside the pod">tmux session</dt>
                <dd class="mono">{String(t.tmux_session)}</dd>
              </>
            )}
            {/* Every memory this Build was given, looked up or saved (#955).
                Re-fetched each time the Info tab opens and when the status
                changes. A bare terminal has no agent, so nothing to show. */}
            {t.kind !== 'terminal' && (
              <>
                <dt title="Memories this build was given, looked up or saved">Memories</dt>
                <dd>
                  <MemoriesUsed
                    load={() => getTaskMemory(t.task_id)}
                    reloadKey={`${t.task_id}:${t.status}`}
                    emptyText="None used"
                  />
                </dd>
              </>
            )}
            {t.hook_delivery && (
              <>
                <dt title="Delivery status of the completion hook POSTed to response_url">Hook delivery</dt>
                <dd>
                  {t.hook_delivery.state === 'delivered' ? (
                    <span class="ok">delivered (attempt {t.hook_delivery.attempts})</span>
                  ) : (
                    <span class="danger">
                      failed after {t.hook_delivery.attempts} attempt
                      {t.hook_delivery.attempts === 1 ? '' : 's'}
                      {t.hook_delivery.last_error ? ` — ${t.hook_delivery.last_error}` : ''}.
                      {' '}Retry via <span class="mono">POST /api/claude/tasks/{taskId}/redeliver-hook</span>.
                    </span>
                  )}
                </dd>
              </>
            )}
          </dl>
        )}
        {tab === 'subagents' && (
          <SubagentsTab taskId={taskId} />
        )}
      </div>
      <ConfirmDialog
        open={confirmKill}
        title="Kill this task?"
        body="The tmux session will be terminated. Output and history are preserved — you just can't send any more messages or attach a terminal."
        confirmLabel="Kill task"
        destructive
        onConfirm={confirmKillNow}
        onCancel={() => setConfirmKill(false)}
      />
      <PromptDialog
        open={renameOpen}
        title="Rename task"
        body="Pick a short, memorable name. The original task_id never changes."
        initial={t?.name ?? ''}
        placeholder="e.g. PR review #42"
        confirmLabel="Save name"
        onConfirm={confirmRename}
        onCancel={() => setRenameOpen(false)}
      />
    </article>
  );
}

/** An in-app link to another Build: a real <a>, so a modifier or middle
 *  click still opens it in a new tab. */
function TaskLink({ id, label }: { id: string; label: string }) {
  const path = `/tasks/${encodeURIComponent(id)}`;
  return (
    <a
      class="td-link"
      href={routeHref(path)}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        e.preventDefault();
        navigate(path);
      }}
    >
      {label}
    </a>
  );
}

/** The Build's gauge off its usage ledger (`usage.context_gauge`, #946), or
 *  null — TaskDetail's index signature types `usage` as unknown. */
function buildGauge(task: TaskDetailType): ContextGaugeData | null {
  const u = task.usage as { context_gauge?: ContextGaugeData | null } | null | undefined;
  return u && typeof u === 'object' ? u.context_gauge ?? null : null;
}

/** Skinny unified bar replacing the prior 3 stacked rows (task header,
 *  meta strip, term-pane action bar). Holds: status dot, scroll-mode
 *  indicator, tabs, fullscreen toggle (Preview only), and a single
 *  Settings menu that absorbs every per-task action. */
function TaskBar({
  task, tab, setTab, visibleTabs, subagentsCount, isLive, isSessionTab,
  copied, busy, onCopyLink, onPaste, onRename, onKill, onClose,
}: {
  task: TaskDetailType;
  tab: DetailTab;
  setTab: (t: DetailTab) => void;
  visibleTabs: DetailTab[];
  subagentsCount: number;
  isLive: boolean;
  isSessionTab: boolean;
  copied: boolean;
  busy: boolean;
  onCopyLink: () => void;
  onPaste: () => void;
  onRename: () => void;
  onKill: () => void;
  onClose?: () => void;
}) {
  const s = getSessionSignals(task.task_id);
  const uploadRef = useRef<HTMLInputElement | null>(null);
  // Hidden file input — clicking the menu item just synthesizes a click
  // on the input so we get the native picker without restructuring the
  // popover (popovers don't host functional inputs cleanly).
  function pickFile() {
    uploadRef.current?.click();
  }
  function onFileChosen(e: Event) {
    const input = e.target as HTMLInputElement;
    const f = input.files?.[0];
    if (f) void uploadFileToTask(task.task_id, f);
    input.value = '';
  }
  const phase = s.phase.value;
  const scrollOn = s.scrollMode.value;

  return (
    <div class="td-bar" role="toolbar" aria-label="Task controls">
      {/* Status dot — color reflects TerminalPane phase. Click to reattach. */}
      <button
        type="button"
        class={`td-bar-dot td-bar-dot-${phase}`}
        title={
          phase === 'ready' ? 'Attached — click to reattach'
          : phase === 'preparing' ? 'Preparing session…'
          : 'Error attaching — click to retry'
        }
        aria-label={`Session ${phase}, click to reattach`}
        onClick={() => triggerReattach(task.task_id)}
        disabled={!isSessionTab}
      />
      {scrollOn && (
        <span class="td-bar-scroll mono" title="Scroll mode active — click in the menu to exit">
          SCROLL
        </span>
      )}
      <nav class="td-bar-tabs" role="tablist">
        {visibleTabs.map((id) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            class={`td-bar-tab ${tab === id ? 'td-bar-tab-active' : ''}`}
            onClick={() => setTab(id)}
            title={TAB_HELP[id]}
          >
            {TAB_LABELS[id]}
            {id === 'subagents' && subagentsCount > 0 && (
              <span class="td-bar-tab-count">{subagentsCount}</span>
            )}
          </button>
        ))}
      </nav>
      <span class="td-bar-grow" />
      {/* Context-window + prompt-cache gauge for the Build's latest API call
          (#946), from the usage ledger the server already keeps (#574). */}
      <ContextGauge gauge={buildGauge(task)} compact />
      {/* Hidden file input must live in the DOM near the trigger so
          synthetic click works. Outside the popover panel so its lifecycle
          isn't bound to popover open/close. */}
      <MutatorOnly>
        <input
          ref={uploadRef}
          type="file"
          hidden
          onChange={onFileChosen}
        />
      </MutatorOnly>
      {tab === 'preview' && (
        <button
          type="button"
          class="td-bar-icon-btn"
          onClick={() => (previewFullscreen.value = !previewFullscreen.value)}
          title={previewFullscreen.value ? 'Exit fullscreen (Esc)' : 'Fullscreen preview'}
          aria-label={previewFullscreen.value ? 'Exit fullscreen' : 'Fullscreen'}
        >
          <Icon name={previewFullscreen.value ? 'fullscreen-exit' : 'fullscreen'} size={14} />
        </button>
      )}
      {/* Always reachable: the list's own "New build" button is hidden while
          the list is collapsed, in fullscreen, and on mobile with a Build
          open, which left a finished Build's page with no way to start one. */}
      {/* Labelled, and the accent button once this Build has finished --
          starting another is then the obvious next step. Narrow screens
          keep only the icon so the tabs still fit (detail.css). */}
      <MutatorOnly>
        <Button
          size="sm"
          variant={isLive ? 'secondary' : 'primary'}
          class="td-bar-new-build"
          onClick={() => (drawerOpen.value = 'new-task')}
          title="New build"
          aria-label="New build"
        >
          <Icon name="plus" size={12} />
          <span class="td-bar-new-build-label">New build</span>
        </Button>
      </MutatorOnly>
      <PopoverMenu
        align="right"
        trigger={({ onClick, ref, 'aria-expanded': ex }) => (
          <button
            type="button"
            class="td-bar-icon-btn"
            onClick={onClick}
            ref={ref as (el: HTMLButtonElement | null) => void}
            aria-expanded={ex}
            aria-haspopup="menu"
            title="Task settings + actions"
            aria-label="Open task menu"
          >
            <Icon name="settings" size={14} />
          </button>
        )}
      >
        {(close) => (
          <>
            <PopoverSection>Session</PopoverSection>
            <PopoverItem
              disabled={!isSessionTab || phase === 'preparing'}
              onClick={() => { triggerReattach(task.task_id); close(); }}
              hint="↻"
            >
              Reattach
            </PopoverItem>
            <MutatorOnly>
              <PopoverItem
                disabled={!isLive}
                onClick={() => { void onPaste(); close(); }}
                hint="⌘V"
              >
                {tab === 'message' ? 'Paste into message box' : 'Paste from clipboard'}
              </PopoverItem>
            </MutatorOnly>
            <MutatorOnly>
              <PopoverItem
                disabled={phase !== 'ready'}
                onClick={() => { pickFile(); close(); }}
              >
                Upload file…
              </PopoverItem>
            </MutatorOnly>
            <MutatorOnly>
              <PopoverItem
                disabled={phase !== 'ready'}
                onClick={() => { void toggleScrollMode(task.task_id); close(); }}
              >
                {scrollOn ? 'Exit scroll mode' : 'Scroll mode'}
              </PopoverItem>
            </MutatorOnly>
            <PopoverItem
              onClick={() => { void openTerminalInNewTab(task.task_id); close(); }}
            >
              Open in new tab
            </PopoverItem>
            <PopoverDivider />
            <PopoverSection>Task</PopoverSection>
            <PopoverItem
              disabled={busy}
              onClick={() => { onCopyLink(); close(); }}
            >
              {copied ? 'Copied' : 'Copy link'}
            </PopoverItem>
            <MutatorOnly>
              <PopoverItem disabled={busy} onClick={() => { onRename(); close(); }}>
                Rename
              </PopoverItem>
            </MutatorOnly>
            <MutatorOnly>
              <PopoverItem
                disabled={busy || !isLive}
                danger
                onClick={() => { onKill(); close(); }}
              >
                Kill session
              </PopoverItem>
            </MutatorOnly>
            {onClose && (
              <>
                <PopoverDivider />
                <PopoverItem onClick={() => { onClose(); close(); }}>
                  Close detail
                </PopoverItem>
              </>
            )}
          </>
        )}
      </PopoverMenu>
    </div>
  );
}
