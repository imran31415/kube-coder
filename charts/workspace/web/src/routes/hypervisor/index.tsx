import { ContextGauge } from '../../components/ContextGauge';
import type { ComponentChildren } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import { Icon } from '../../components/Icon';
import { GuidePanel } from '../../components/GuidePanel';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { EmptyState } from '../../components/primitives/EmptyState';
import { ThreadListSkeleton } from '../../components/primitives/Skeleton';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { useIsMobile } from '../../hooks/useMediaQuery';
import { usePoll } from '../../hooks/usePoll';
import {
  config,
  configError,
  threads,
  deletedThreads,
  deletedLoading,
  activeThreadId,
  activeStatus,
  selectedAssistant,
  selectedModel,
  selectedEffort,
  selectedProject,
  selectedWorkdir,
  newChatMode,
  sendMessage,
  assistantModels,
  assistantEfforts,
  assistantEffortDefault,
  assistantEffortCap,
  assistantNeedsDisclosure,
  assistantMissingKey,
  setSelectedAssistant,
  applyDefaultAssistant,
  setActiveThreadModel,
  setActiveThreadEffort,
  setActiveThreadProject,
  initHypervisor,
  openThread,
  newChat,
  removeThread,
  reviveThread,
  refreshDeletedThreads,
  refreshThreads,
  renameThreadTitle,
  closeThread,
  seedChatConfig,
} from '../../store/hypervisor';
import type { ThreadStatus, HypervisorThread } from '../../api/hypervisor';
import { listWorkdirs, type WorkdirOption } from '../../api/tasks';
import { currentPath, navigate, pathSuffix, routeHref } from '../../store/router';
import { restoreTarget } from '../../store/lastSession';
import { assistantMarker, PROVIDER_KEYS_PATH } from '../../util/assistantReady';
import {
  initProjects,
  matchesProjectDefaults,
  projects,
  projectsError,
  projectsLastFetch,
  selectProject,
  setProjectAssistantDefaults,
  startProjectsPolling,
  stopProjectsPolling,
} from '../../store/projects';
import { serverMode } from '../../store/server-mode';
import { setDefaultAssistant } from '../../api/defaultAssistant';
import { pushToast, railCollapsed } from '../../store/ui';
import { ctoHandoff } from '../../store/feed';
import { justOnboarded } from '../../store/onboarding';
import { refreshClaudeReady } from '../../store/claude';
import { CtoWelcome } from './CtoWelcome';
import { BottomSheet } from '../../components/BottomSheet';
import { Modal } from '../../components/Modal';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { BriefPanel, BriefTab } from './BriefPanel';
import { SearchSelect } from '../../components/primitives/SearchSelect';
import { Chat } from './Chat';
import { ttsSupported, speakReplies, setSpeakReplies } from './voice';
import { wideChat, setWideChat } from './chatWidth';
import { partitionThreads, type ChatTab } from './chatTabs';
import {
  filterByMode,
  hasMixedModes,
  personaHint,
  personaLabel,
  type ThreadModeFilter,
} from './threadMode';
import { groupByProject, isUngrouped } from './projectGroups';
import {
  ago,
  lastStartedChat,
  newChatPrefill,
  projectFolder,
  projectSetsModel,
  recentModels,
  recentProjects,
} from './runDefaults';
import { hasUnseenActivity, pulseLabel, pulseOf } from './projectPulse';
import {
  BRIEF_AUTO_COLLAPSE_MAX,
  BRIEF_COLLAPSED_KEY,
  SIDEBAR_W_DEFAULT,
  SIDEBAR_W_KEY,
  SIDEBAR_W_MAX,
  SIDEBAR_W_MIN,
  SIDEBAR_COLLAPSED_KEY,
  chatGridTemplate,
  clampSidebarW,
  initialSidebarW,
  readPaneCollapsed,
  resolvePaneCollapsed,
  writePaneCollapsed,
} from './sidebarSplit';
import './hypervisor.css';

function statusLabel(s: string): string {
  if (s === 'running') return 'thinking';
  return s || 'idle';
}

/** Read a persisted pane-collapse choice, tolerating a blocked localStorage. */
function readPane(key: string): boolean | null {
  try {
    return readPaneCollapsed(localStorage.getItem(key));
  } catch {
    return null;
  }
}

/** Abbreviate the workspace home for compact display: /home/dev/Umi → ~/Umi. */
function shortDir(path: string): string {
  return path.replace(/^\/home\/[^/]+/, '~');
}

/** A project's stored assistant defaults as one comparable key. */
function defaultsKey(
  p: { default_assistant?: string; default_model?: string; default_effort?: string } | null,
): string {
  return p
    ? [p.default_assistant ?? '', p.default_model ?? '', p.default_effort ?? ''].join('\u0000')
    : '';
}

export function HypervisorRoute() {
  const isMobile = useIsMobile();
  const [settingsOpen, setSettingsOpen] = useState(false);
  // "How Chat works" opens on demand from the header instead of occupying a
  // permanent row above the transcript.
  const [guideOpen, setGuideOpen] = useState(false);
  const settingsBtnRef = useRef<HTMLButtonElement | null>(null);
  const settingsPanelRef = useRef<HTMLDivElement | null>(null);
  // Desktop dropdown: dismiss on Escape or a click outside the panel/button.
  // SearchSelect's option list renders inside the panel (position:fixed, not
  // portalled), so picking an option doesn't count as "outside". That is only
  // safe here because the desktop panel has no transform once its 140ms
  // entrance ends; the phone sheet and Chats drawer keep one, so the pickers
  // there render `inline` instead (see SearchSelect.tsx).
  useEffect(() => {
    if (!settingsOpen || isMobile) return;
    function onDown(e: MouseEvent) {
      const t = e.target as Node | null;
      if (settingsPanelRef.current?.contains(t) || settingsBtnRef.current?.contains(t)) return;
      setSettingsOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape' && !e.defaultPrevented) setSettingsOpen(false);
    }
    window.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [settingsOpen, isMobile]);
  // Wide enough to render three columns, too narrow for the chat to be
  // comfortable between them → the brief folds to its edge tab by default.
  const cramped = useMediaQuery(`(max-width: ${BRIEF_AUTO_COLLAPSE_MAX}px)`);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  // Desktop: the Chats pane can collapse to a "Chats N" badge in the chat
  // header so the conversation gets the full width. Persisted per browser.
  const [chatsCollapsed, setChatsCollapsedState] = useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
    } catch {
      return false;
    }
  });
  function setChatsCollapsed(v: boolean) {
    setChatsCollapsedState(v);
    try {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, v ? '1' : '0');
    } catch {
      /* noop */
    }
  }
  const [chatTab, setChatTab] = useState<ChatTab>('active');
  const [threadsReady, setThreadsReady] = useState(false);
  const enteredBareRef = useRef(!pathSuffix(currentPath.value).split('/')[0]);
  const firstListPoll = useRef(true);
  usePoll(() => {
    // initHypervisor already loaded the list; avoid a second immediate fetch.
    if (firstListPoll.current) { firstListPoll.current = false; return; }
    return refreshThreads({ rethrow: true });
  }, 5000, { enabled: threadsReady });
  // Which thread modes the list shows (#683). 'all' is the default and the
  // only state a workspace that has never started a CTO chat ever sees.
  const [modeFilter, setModeFilter] = useState<ThreadModeFilter>('all');
  // Brief pane (#683). `null` = the user has never toggled it, so the width
  // heuristic decides; an explicit choice is persisted and wins from then on.
  const [briefChoice, setBriefChoice] = useState<boolean | null>(() =>
    readPane(BRIEF_COLLAPSED_KEY),
  );
  // Mobile shows the brief as a bottom sheet rather than a third column.
  const [briefSheetOpen, setBriefSheetOpen] = useState(false);
  // Transient feedback for "Set as project default" — the write is a one-shot
  // with no other visible result, so it has to say something.
  const [savingDefault, setSavingDefault] = useState(false);
  const [savedDefault, setSavedDefault] = useState(false);
  // First-win landing (#487): a user arriving straight from onboarding gets a
  // build-first opener. Capture the transient flag at mount and clear the
  // signal so a later visit in the same session shows the normal welcome.
  const [firstWin] = useState(() => justOnboarded.value);
  const justOnboardedAtMount = firstWin;
  // The chat awaiting delete-confirmation (null when the dialog is closed).
  const [pendingDelete, setPendingDelete] = useState<HypervisorThread | null>(null);
  // "Recently deleted" is collapsed by default; expanding it lazy-loads the
  // tombstones so the common case never pays for the extra request.
  const [trashOpen, setTrashOpen] = useState(false);
  // Inline rename: the thread whose title is being edited, plus its draft text.
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState('');
  // Workspace folders for the new-chat workdir picker (#345). Same source as
  // the Build tab's picker; empty list → free-text fallback.
  const [dirs, setDirs] = useState<WorkdirOption[]>([]);

  // Phone settings sheet (smart run defaults). "More…" reveals the full model /
  // project list; Advanced folds the settings people rarely change. All three
  // start collapsed every time the sheet opens.
  const [modelsMore, setModelsMore] = useState(false);
  const [projectsMore, setProjectsMore] = useState(false);
  const [advOpen, setAdvOpen] = useState(false);
  useEffect(() => {
    if (settingsOpen) return;
    setModelsMore(false);
    setProjectsMore(false);
    setAdvOpen(false);
  }, [settingsOpen]);
  // "Same as last chat" prefill for a new chat on a phone: done once per visit
  // to the new-chat state, never for a handoff or first-win landing (those
  // carry their own intent), and remembered so the sheet can say so.
  const prefilledRef = useRef(false);
  const skipPrefillRef = useRef(false);
  const [prefilledProject, setPrefilledProject] = useState<string | null>(null);
  // Set by the prefill when it has already seeded the project's defaults, so
  // the seed effect below does not run again and overwrite the prefilled model.
  const skipSeedKeyRef = useRef<string | null>(null);
  // The folder last copied from a project, so switching to a project without
  // one can put the default back — but never a folder the user chose.
  const followedDirRef = useRef<string | null>(null);

  // Draggable sidebar splitter (#350, desktop only) — resizes the chat column
  // against the sidebar. Mirrors the Build tab's TerminalPane split handle:
  // pointer capture keeps the drag alive over the transcript's embedded
  // iframes, and a dragging class additionally turns off their pointer-events
  // so no embedded document swallows the stream. Width persists per browser.
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [sidebarW, setSidebarW] = useState<number>(() => {
    try {
      return initialSidebarW(localStorage.getItem(SIDEBAR_W_KEY));
    } catch {
      return SIDEBAR_W_DEFAULT;
    }
  });
  const [splitDragging, setSplitDragging] = useState(false);
  const sidebarWRef = useRef(sidebarW);
  sidebarWRef.current = sidebarW;

  function persistSidebarW(px: number) {
    try {
      localStorage.setItem(SIDEBAR_W_KEY, String(Math.round(px)));
    } catch {
      /* noop */
    }
  }
  function onSplitPointerDown(e: PointerEvent) {
    e.preventDefault();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    setSplitDragging(true);
  }
  function onSplitPointerMove(e: PointerEvent) {
    if (!splitDragging) return;
    const el = rootRef.current;
    if (!el) return;
    setSidebarW(clampSidebarW(e.clientX - el.getBoundingClientRect().left));
  }
  function onSplitPointerUp() {
    if (!splitDragging) return;
    setSplitDragging(false);
    persistSidebarW(sidebarWRef.current);
  }
  function resetSplit() {
    setSidebarW(SIDEBAR_W_DEFAULT);
    persistSidebarW(SIDEBAR_W_DEFAULT);
  }

  useEffect(() => {
    // A "Discuss with CTO" handoff from the Feed (#470) overrides the usual
    // restore: it means "start a CTO chat about THIS, filed under its project,
    // with this context prefix already said". Consumed here because the /cto
    // page that used to consume it is now a redirect into this route (#683).
    const handoff = ctoHandoff.value;
    if (handoff) {
      ctoHandoff.value = null;
      newChatMode.value = 'cto';
      selectedProject.value = handoff.projectId || '';
    }
    // Consume the one-shot first-win flag so it never re-triggers on a later
    // same-session visit (the captured `firstWin` local still drives this mount).
    if (justOnboarded.value) justOnboarded.value = false;

    // On a bare /hypervisor entry (tab click, returning to the app), reopen
    // the chat the user last had open — or the newest one — once the thread
    // list is in. Mount-only, so the sidebar's "New" button and mobile back
    // (in-route navigations to the bare path) still mean "new chat" and are
    // never fought; a deep link (/hypervisor/<id>) always wins. A handoff or a
    // first-win landing wants a NEW chat, so neither restores.
    const enteredBare = !pathSuffix(currentPath.value).split('/')[0];
    const wantsNewChat = !!handoff || justOnboardedAtMount;
    skipPrefillRef.current = wantsNewChat;
    let cancelled = false;
    void initHypervisor().then(() => {
      if (cancelled) return;
      setThreadsReady(true);
      if (handoff) {
        // The thread list is in, so a send now creates the bound thread and
        // lands the prefix as its first turn.
        void sendMessage(handoff.text);
        return;
      }
      if (!enteredBare || wantsNewChat) return;
      // Re-check the world after the async load: the user may have navigated
      // away, opened a chat, or started composing a new thread meanwhile.
      if (!currentPath.value.startsWith('/hypervisor')) return;
      if (pathSuffix(currentPath.value).split('/')[0] || activeThreadId.value) return;
      const id = restoreTarget('hypervisor', threads.value.map((t) => t.id));
      if (id) navigate(`/hypervisor/${encodeURIComponent(id)}`, true);
    });
    listWorkdirs().then(setDirs).catch(() => setDirs([]));
    // Projects back the chat↔project binding (#358): the picker's options, the
    // sidebar's group labels and pulse, and the brief pane. Zero-touch
    // discovery runs once per page load — it used to be the /cto page's
    // bootstrap, and with that page gone this is where new projects are found.
    void initProjects();
    // Know whether Claude is connected so the CTO welcome can offer the connect
    // panel instead of firing a doomed build (#494).
    void refreshClaudeReady();
    return () => {
      cancelled = true;
      closeThread();
    };
  }, []);

  // URL-driven thread selection: `/hypervisor/<id>` opens that thread, a bare
  // `/hypervisor` shows the new-chat state. This makes the Desktop composer
  // (and Activity widget) able to deep-link straight into a chat, and keeps
  // back/forward + refresh honest. Mirrors how the Tasks route reads its id.
  useEffect(() => {
    const id = pathSuffix(currentPath.value).split('/')[0] || null;
    if (id) {
      if (id !== activeThreadId.value) void openThread(id);
    } else if (activeThreadId.value) {
      newChat();
    }
  }, [currentPath.value]);

  const cfg = config.value;
  const list = threads.value;
  const active = activeThreadId.value;
  const activeThread = list.find((t) => t.id === active) ?? null;
  const status = activeStatus.value;

  // Brief pane (#683). Shown for ANY project-bound chat, not just CTO ones —
  // freeing the deterministic brief from the AI CTO page is the point. A chat
  // with no project bound keeps exactly the two-column layout Chat has always
  // had. Only an OPEN chat can have a binding worth briefing on; the new-chat
  // project picker is a default, not a subject.
  const boundProject = (activeThread?.project_id || '') || '';
  const briefShown = !!boundProject;
  const briefCollapsed =
    !isMobile && resolvePaneCollapsed(briefChoice, cramped);

  // Point the projects store at the open chat's project so BriefPanel — which
  // reads `brief` / `selectedProjectId` — renders that chat's brief. This is
  // also what stamps `last_seen_at` now that the AI CTO page's rail no longer
  // owns the stamp (#683): "you opened a chat filed under this project" is the
  // same signal the rail's "you looked at this project" was.
  useEffect(() => {
    if (!boundProject) return;
    void selectProject(boundProject);
  }, [boundProject]);

  // The brief is live (a decision the agent records shows up without a reload),
  // so subscribe only while a brief is actually on screen.
  useEffect(() => {
    if (!briefShown) return;
    startProjectsPolling();
    return () => stopProjectsPolling();
  }, [briefShown]);

  // Mode (#683). `ctoEnabled` no longer means "the /cto page exists" — it means
  // "CTO mode is offered". With the flag off the picker never renders and the
  // workspace behaves exactly as it does with the feature disabled today.
  const modeOffered = serverMode.value.ctoEnabled !== false;
  // A thread's mode is fixed at creation (its preamble is delivered once, on
  // turn 1), so with a chat open the control shows THAT chat's mode read-only —
  // same two-mode shape as the Folder picker (#637).
  const newMode = newChatMode.value;
  const ctoComposing = !active && newMode === 'cto';

  // Model switcher (#308): an open thread uses its own assistant + stored model;
  // a not-yet-created chat uses the sidebar's assistant + new-thread default.
  const effectiveAssistant = active ? activeThread?.assistant || '' : selectedAssistant.value;
  const models = assistantModels(effectiveAssistant);
  const currentModel = active
    ? activeThread?.model || models[0] || ''
    : selectedModel.value || models[0] || '';

  // Non-null when the agent a NEW chat would use is installed but keyless
  // (#702). An OPEN thread is left alone: it already exists, and its own turns
  // report their own errors.
  const agentMissingKey = activeThreadId.value
    ? null
    : assistantMissingKey(effectiveAssistant);
  // Effort selector (#362), twin of the model switcher. Same 5-stop list for
  // every assistant that has a knob (empty → hidden); a pick above the
  // assistant's native cap is honestly shown as "→ <cap>".
  const efforts = assistantEfforts(effectiveAssistant);
  const effortDefault = assistantEffortDefault(effectiveAssistant);
  const currentEffort = active
    ? activeThread?.effort || effortDefault || ''
    : selectedEffort.value || effortDefault || '';
  const effortCap = assistantEffortCap(effectiveAssistant);
  const effortClamped =
    !!effortCap &&
    efforts.indexOf(currentEffort) > efforts.indexOf(effortCap);

  // One list for every mode (#683). The chip narrows it; it never hides a
  // thread by default, and the row only appears once the workspace actually
  // holds more than one mode.
  const showModeChips = hasMixedModes(list);
  const modeFiltered = showModeChips ? filterByMode(list, modeFilter) : list;

  // Split into what you're working with now vs. older chats. Derived purely
  // from status + updated_at (see chatTabs.ts) — no server change needed.
  const { active: activeThreads, past: pastThreads } = partitionThreads(
    modeFiltered,
    active,
    Date.now(),
  );
  const shown = chatTab === 'active' ? activeThreads : pastThreads;

  // Project binding (#358). The picker offers the registry's projects (hidden
  // entirely when there are none, so an unprojected workspace is unchanged);
  // with a chat open it re-files THAT chat, otherwise it sets what the next new
  // chat is filed into — same two-mode behaviour as the model/effort pickers.
  const projectList = projects.value;
  const currentProject = active ? activeThread?.project_id ?? '' : selectedProject.value;
  // Sub-group the visible tab by project so chats from different projects don't
  // interleave. Headers are dropped when nothing is filed (single empty group).
  const groups = groupByProject(shown, projectList);

  // Per-project assistant defaults (#483), moved off the AI CTO page's gear and
  // beside the pickers they describe (#683). The record to write to is the one
  // this chat is filed into — the open chat's project, or what the next new
  // chat will be filed into.
  const boundRecord = projectList.find((p) => p.id === currentProject) ?? null;
  const liveSelection = {
    assistant: effectiveAssistant,
    model: currentModel,
    effort: currentEffort,
  };
  const isProjectDefault = matchesProjectDefaults(boundRecord, liveSelection);

  // Seed the next new chat's dials from the project it will be filed into, the
  // way the CTO page seeded its own from the rail's selection. Only with no
  // chat open: an open chat carries its own assistant and model, and re-seeding
  // would silently overrule them.
  const boundDefaults = defaultsKey(boundRecord);
  const cfgLoaded = !!cfg;
  useEffect(() => {
    if (active || !cfgLoaded || !boundRecord) return;
    const key = `${currentProject}\u0000${boundDefaults}`;
    const skip = skipSeedKeyRef.current === key;
    skipSeedKeyRef.current = null;
    if (skip) return; // the phone prefill just seeded this exact record
    seedChatConfig(boundRecord);
    // Keyed on the stored fields (plus the config's arrival, which is what makes
    // the per-assistant model/effort lists knowable) so switching projects
    // re-seeds without stomping an in-session pick on every render.
  }, [active, cfgLoaded, currentProject, boundDefaults]);

  // Phone: a NEW chat starts as "same as last chat" — the project and model of
  // the chat the user started most recently, read from their own chat list.
  // A project's saved defaults still win: the project record is seeded first,
  // and the last chat's model only applies when the project stores none.
  // Desktop is unchanged.
  const projectsReady = projectsLastFetch.value !== null || !!projectsError.value;
  useEffect(() => {
    if (active) {
      prefilledRef.current = false;
      setPrefilledProject(null);
      return;
    }
    if (!isMobile || prefilledRef.current || !cfgLoaded || !threadsReady || !projectsReady) return;
    prefilledRef.current = true;
    if (skipPrefillRef.current || newChatMode.value === 'cto') return;
    const last = lastStartedChat(threads.value);
    if (!last) return;
    const all = projects.value;
    const { project } = newChatPrefill(last, all, '', []);
    const before = selectedProject.value;
    if (project !== null) selectedProject.value = project;
    const rec = all.find((p) => p.id === selectedProject.value) ?? null;
    if (rec) {
      seedChatConfig(rec);
      if (selectedProject.value !== before) {
        skipSeedKeyRef.current = `${rec.id}\u0000${defaultsKey(rec)}`;
      }
    }
    if (!projectSetsModel(rec)) {
      const assistant = selectedAssistant.value;
      const { model } = newChatPrefill(last, all, assistant, assistantModels(assistant));
      if (model) selectedModel.value = model;
    }
    setPrefilledProject(project);
  }, [active, isMobile, cfgLoaded, threadsReady, projectsReady]);

  // Phone: a new chat's folder follows its project's folder when the project
  // has one. Only on a project change, so a folder picked afterwards sticks.
  const boundFolder = projectFolder(boundRecord);
  useEffect(() => {
    if (!isMobile || active || ctoComposing) return;
    if (boundFolder) {
      selectedWorkdir.value = boundFolder;
      followedDirRef.current = boundFolder;
    } else if (followedDirRef.current && selectedWorkdir.value === followedDirRef.current) {
      selectedWorkdir.value = cfg?.workdir || '';
      followedDirRef.current = null;
    }
  }, [isMobile, active, ctoComposing, currentProject, boundFolder]);
  const flatList = isUngrouped(groups);

  // If there's nothing to show under Active but there is history, land the user
  // on Past so the list isn't misleadingly empty. Only nudges while sitting on
  // an empty Active tab, so a deliberate switch back isn't fought.
  useEffect(() => {
    if (chatTab === 'active' && activeThreads.length === 0 && pastThreads.length > 0) {
      setChatTab('past');
    }
  }, [chatTab, activeThreads.length, pastThreads.length]);

  // Lazy-load the trash the first time the user opens "Recently deleted".
  useEffect(() => {
    if (trashOpen) void refreshDeletedThreads();
  }, [trashOpen]);

  // Never leave the picker holding a mode the workspace does not offer — the
  // flag is read at boot, so a stale 'cto' would otherwise survive it (#683).
  useEffect(() => {
    if (!modeOffered && newChatMode.value) newChatMode.value = '';
  }, [modeOffered]);

  if (cfg && cfg.enabled === false) {
    return (
      <div class="route route-hypervisor">
        <EmptyState
          icon={<Icon name="hypervisor" size={26} />}
          title="Chat is disabled"
          description={
            <>
              Enable it in the workspace chart (<code>hypervisor.enabled</code>).
            </>
          }
        />
      </div>
    );
  }

  function pick(id: string) {
    // Drive selection through the URL so refresh/back/forward stay honest;
    // the path effect above calls openThread(id).
    navigate(`/hypervisor/${encodeURIComponent(id)}`);
    setSidebarOpen(false);
  }

  async function saveProjectDefaults() {
    if (!boundRecord) return;
    setSavingDefault(true);
    try {
      await setProjectAssistantDefaults(boundRecord.id, {
        default_assistant: liveSelection.assistant,
        default_model: liveSelection.model,
        default_effort: liveSelection.effort,
      });
      setSavedDefault(true);
      window.setTimeout(() => setSavedDefault(false), 2000);
    } catch {
      /* setProjectAssistantDefaults rolls the list back; the button re-enables */
    } finally {
      setSavingDefault(false);
    }
  }

  function toggleBrief() {
    const next = !briefCollapsed;
    setBriefChoice(next);
    try {
      localStorage.setItem(BRIEF_COLLAPSED_KEY, writePaneCollapsed(next));
    } catch {
      /* noop */
    }
  }

  function startRename(id: string, title: string) {
    setRenamingId(id);
    setDraftTitle(title || '');
  }

  function cancelRename() {
    setRenamingId(null);
    setDraftTitle('');
  }

  function commitRename(id: string) {
    const next = draftTitle.trim();
    if (next) void renameThreadTitle(id, next);
    cancelRename();
  }

  function renderThread(t: HypervisorThread) {
    // A thread's mode is read-only (#683): it is fixed at creation, because the
    // preamble that defines it is delivered once, on turn 1.
    const modeBadge = personaLabel(t.persona);
    return renamingId === t.id ? (
      <div
        key={t.id}
        class={`hv-thread hv-thread-renaming ${active === t.id ? 'hv-thread-active' : ''}`}
      >
        <input
          class="hv-thread-rename-input"
          value={draftTitle}
          autoFocus
          maxLength={80}
          aria-label="Chat name"
          onInput={(e) => setDraftTitle((e.target as HTMLInputElement).value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitRename(t.id);
            else if (e.key === 'Escape') cancelRename();
          }}
          onBlur={() => commitRename(t.id)}
        />
        <button
          type="button"
          class="hv-thread-rename-save"
          title="Save name"
          aria-label="Save name"
          // mousedown fires before the input's blur, so the click isn't
          // swallowed by the blur-commit teardown.
          onMouseDown={(e) => {
            e.preventDefault();
            commitRename(t.id);
          }}
        >
          <Icon name="check" size={12} />
        </button>
      </div>
    ) : (
      <div key={t.id} class={`hv-thread ${active === t.id ? 'hv-thread-active' : ''}`}>
        <button
          type="button"
          class="hv-thread-open"
          onClick={() => pick(t.id)}
          onDblClick={() => startRename(t.id, t.title)}
          title={t.title}
        >
          <span class={`hv-dot hv-dot-${t.status}`} aria-hidden="true" />
          <span class="hv-thread-body">
            <span class="hv-thread-title">{t.title || 'New chat'}</span>
            <span class="hv-thread-agent">
              {modeBadge && (
                <span class="hv-thread-mode" title={personaHint(t.persona)}>
                  {modeBadge}
                </span>
              )}
              {t.assistant}
              {t.workdir ? ` · ${shortDir(t.workdir)}` : ''}
            </span>
            <span class="sr-only">{t.status}</span>
          </span>
        </button>
        <button
          type="button"
          class="hv-thread-rename"
          title="Rename chat"
          aria-label="Rename chat"
          onClick={() => startRename(t.id, t.title)}
        >
          <Icon name="pencil" size={12} />
        </button>
        <button
          type="button"
          class="hv-thread-del"
          title="Delete chat"
          aria-label="Delete chat"
          onClick={() => setPendingDelete(t)}
        >
          <Icon name="close" size={12} />
        </button>
      </div>
    );
  }

  // Agent / Mode / Folder — what a NEW chat is created with, and read-only for
  // an open chat (all three are fixed at creation). One definition, rendered in
  // the Chats sidebar on desktop and in the settings sheet's Advanced section
  // on phones, so both surfaces keep exactly the same semantics.
  function agentPicker(compact: boolean, after?: ComponentChildren) {
    return (
      <label class="hv-agent-picker">
        <span class="hv-eyebrow">Agent</span>
        <SearchSelect
          inline={isMobile}
          class="hv-agent-select"
          ariaLabel="Chat agent"
          value={activeThreadId.value ? activeThread?.assistant || '' : selectedAssistant.value}
          disabled={!!activeThreadId.value}
          placeholder={activeThreadId.value ? activeThread?.assistant || 'Loading agent…' : undefined}
          onChange={(v) => setSelectedAssistant(v)}
          options={(cfg?.assistants ?? []).map((a) => ({
            value: a.id,
            label: `${a.label}${assistantMarker(a)}`,
            hint: [a.free ? 'free' : '', a.model || ''].filter(Boolean).join(' · '),
          }))}
        />
        {!activeThreadId.value &&
          !cfg?.readOnly &&
          !agentMissingKey &&
          selectedAssistant.value &&
          selectedAssistant.value !== (cfg?.defaultAssistant || 'claude') && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                const chosen = selectedAssistant.value;
                void setDefaultAssistant(chosen)
                  .then((r) => {
                    applyDefaultAssistant(r.effective);
                    const lbl =
                      (cfg?.assistants ?? []).find((a) => a.id === r.effective)?.label ||
                      r.effective;
                    pushToast(`Default harness set to ${lbl}`, { kind: 'success' });
                  })
                  .catch((err) => {
                    pushToast(
                      err instanceof Error ? err.message : 'Could not update default harness',
                      { kind: 'danger' },
                    );
                  });
              }}
            >
              Set as default
            </Button>
          )}
        {activeThreadId.value && !compact && <span class="muted">Start a new chat to change agents.</span>}
        {after}
      </label>
    );
  }
  // The missing-key alert (#702) and the free-model training note (#395) are
  // consequences, not settings: on a phone they stay in plain view rather than
  // folding into Advanced with the picker that causes them.
  const agentAlerts = (
    <>
      {/* Installed but unauthenticated (#702) — the entry is offered so the
          user can find it, and says what it wants instead of opening a chat
          whose every turn fails with "Authentication Fails". The composer
          refuses to send while this is showing (see Chat.tsx). */}
      {agentMissingKey && (
        <span class="hv-agent-disclosure" role="alert">
          {agentMissingKey}{' '}
          <a
            href={routeHref(PROVIDER_KEYS_PATH)}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open provider settings
          </a>
        </span>
      )}
      {assistantNeedsDisclosure(effectiveAssistant) && (
        <span class="hv-agent-disclosure" role="note">
          ⚠️ Free models may use your prompts + code for training — avoid
          confidential data. Add your own key in Settings → Provider keys.
        </span>
      )}
    </>
  );
  const modePicker = (
    <>
      {/* Mode (#683) — which preamble a NEW chat is created with. Maps 1:1
          onto the server's existing `persona` field: no new server concept,
          and existing CTO threads need no migration. Applied at creation,
          because the preamble is delivered once, on turn 1 — so with a chat
          open this shows THAT chat's mode, read-only, exactly like the Folder
          picker below. Hidden entirely when the workspace doesn't offer CTO
          mode. Board Processor personas are deliberately absent: those
          threads are machine-created, so they get a badge, not an option. */}
      {modeOffered && (
        <label class="hv-agent-picker">
          <span class="hv-eyebrow">Mode</span>
          {active && activeThread ? (
            <input
              class="hv-agent-select"
              value={personaLabel(activeThread.persona) || 'Workspace'}
              disabled
              aria-label="This chat's mode"
              title={
                personaHint(activeThread.persona) ||
                'A plain workspace chat. Chats keep the mode they were created in — start a New chat to pick a different one.'
              }
            />
          ) : (
            <select
              class="hv-agent-select"
              value={newMode}
              aria-label="Mode for new chats"
              title="The mode a new chat is created in — CTO starts it with the AI CTO's preamble"
              onChange={(e) =>
                (newChatMode.value = (e.target as HTMLSelectElement).value)
              }
            >
              <option value="">Workspace</option>
              <option value="cto">CTO</option>
            </select>
          )}
        </label>
      )}

    </>
  );
  const folderPicker = (
    <>
      {/* Where a NEW chat starts (#345). The backend has always accepted a
          per-thread workdir; this picker finally passes it, so starting an
          agent in a repo no longer burns a first message on `cd`. An open
          thread keeps the folder it was created in — so while a chat is
          open the control shows THAT chat's folder, read-only, instead of
          silently showing the new-chat default (#637). Same open-thread
          semantics as the Model and Effort pickers above. */}
      <label class="hv-agent-picker">
        <span class="hv-eyebrow">Folder</span>
        {active && activeThread ? (
          <input
            class="hv-agent-select"
            value={shortDir(activeThread.workdir || '') || '—'}
            disabled
            aria-label="This chat's folder"
            title={`This chat runs in ${activeThread.workdir || 'its creation folder'}. Chats keep the folder they were created in — start a New chat to pick a different one.`}
          />
        ) : ctoComposing ? (
          // A CTO chat starts in its bound project's folder — the server
          // resolves it from the project record, so this picker has nothing
          // to say. Showing a folder we deliberately don't send would lie.
          <input
            class="hv-agent-select"
            value="Project folder"
            disabled
            aria-label="Folder for new chats"
            title="A CTO chat starts in its project's folder, chosen from the project record."
          />
        ) : dirs.length > 0 ? (
          <SearchSelect
            inline={isMobile}
            class="hv-agent-select"
            ariaLabel="Folder for new chats"
            title="The folder a new chat starts in"
            value={selectedWorkdir.value}
            onChange={(v) => (selectedWorkdir.value = v)}
            // A custom HYPERVISOR_WORKDIR is a real answer the server's list
            // will never contain, so typing one has to be committable.
            allowCustom
            options={[
              // Keep the current value selectable even when it isn't in the
              // server's list (e.g. a custom HYPERVISOR_WORKDIR).
              ...(selectedWorkdir.value &&
              !dirs.some((d) => d.path === selectedWorkdir.value)
                ? [{ value: selectedWorkdir.value, label: selectedWorkdir.value }]
                : []),
              ...dirs.map((d) => ({
                value: d.path,
                label: d.label ?? d.path,
                hint: d.is_git_repo ? 'git' : undefined,
              })),
            ]}
          />
        ) : (
          <input
            class="hv-agent-select"
            value={selectedWorkdir.value}
            onInput={(e) => (selectedWorkdir.value = (e.target as HTMLInputElement).value)}
            aria-label="Folder for new chats"
            placeholder={cfg?.workdir || '/home/dev'}
          />
        )}
      </label>
    </>
  );

  // Chat settings (model / effort / project / voice …) live behind ONE header
  // button instead of a row of pickers — a dropdown on desktop, a bottom sheet
  // on phones. Rendered only while open so the header stays a single line.
  const settingsBody = (
    <div class="hv-cfg-body">
            {models.length > 0 && (
              <label class="hv-cfg-field" title={currentModel ? `Model: ${currentModel}` : 'Model for this chat'}>
                <span class="hv-cfg-label">Model</span>
                <SearchSelect
                  inline={isMobile}
                  class="hv-cfg-select"
                  ariaLabel="Chat model"
                  value={currentModel}
                  disabled={status === 'running'}
                  onChange={(v) => void setActiveThreadModel(v)}
                  options={models.map((m) => ({ value: m, label: m }))}
                />
              </label>
            )}
            {efforts.length > 0 && (
              <label
                class="hv-cfg-field"
                title={
                  effortClamped
                    ? `Reasoning effort: ${currentEffort} — this assistant runs ${effortCap}`
                    : `Reasoning effort: ${currentEffort}`
                }
              >
                <span class="hv-cfg-label">Effort</span>
                <select
                  class="hv-cfg-select"
                  value={currentEffort}
                  disabled={status === 'running'}
                  onChange={(e) =>
                    void setActiveThreadEffort((e.target as HTMLSelectElement).value)
                  }
                  aria-label="Reasoning effort"
                >
                  {efforts.map((lv) => (
                    <option key={lv} value={lv}>
                      {lv}
                    </option>
                  ))}
                </select>
                {effortClamped && (
                  <span class="hv-effort-hint mono" aria-label={`Runs ${effortCap}`}>
                    → {effortCap}
                  </span>
                )}
              </label>
            )}
            {projectList.length > 0 && (
              <label
                class="hv-cfg-field"
                title={
                  active
                    ? 'Project this chat belongs to — applies from the next turn'
                    : 'Project the next new chat is filed into'
                }
              >
                <span class="hv-cfg-label">Project</span>
                <SearchSelect
                  inline={isMobile}
                  class="hv-cfg-select"
                  ariaLabel="Project for this chat"
                  value={currentProject}
                  onChange={(v) => void setActiveThreadProject(v)}
                  emptyLabel="No project"
                  options={[
                    // Keep an unknown binding (archived/deleted project) shown
                    // rather than silently snapping the picker to "No project".
                    ...(currentProject &&
                    !projectList.some((p) => p.id === currentProject)
                      ? [{ value: currentProject, label: currentProject }]
                      : []),
                    ...projectList.map((p) => ({ value: p.id, label: p.name || p.id })),
                  ]}
                />
              </label>
            )}
            {boundRecord && (
              <button
                type="button"
                class="hv-project-default hv-cfg-action"
                disabled={savingDefault || isProjectDefault}
                onClick={() => void saveProjectDefaults()}
                title={
                  isProjectDefault
                    ? `This is already ${boundRecord.name}'s default`
                    : `Make this ${boundRecord.name}'s default agent, model and effort`
                }
              >
                {savedDefault
                  ? 'Saved'
                  : isProjectDefault
                    ? 'Project default'
                    : 'Set as project default'}
              </button>
            )}
            {ttsSupported() && (
              <label class="hv-cfg-switch">
                <span class="hv-cfg-switch-text">
                  <Icon name="speaker" size={14} /> Speak replies aloud
                </span>
                <input
                  type="checkbox"
                  role="switch"
                  checked={speakReplies.value}
                  onChange={(e) => setSpeakReplies((e.target as HTMLInputElement).checked)}
                />
              </label>
            )}
            {/* Drops the ~900px reading measure (desktop only — a phone is
                already narrower than it, so the switch is hidden there). */}
            <label class="hv-cfg-switch hv-cfg-switch-wide" title="Let the conversation use the whole pane instead of a ~900px column">
              <span class="hv-cfg-switch-text">
                <Icon name="width" size={14} /> Full-width chat
              </span>
              <input
                type="checkbox"
                role="switch"
                checked={wideChat.value}
                onChange={(e) => setWideChat((e.target as HTMLInputElement).checked)}
              />
            </label>
            {/* Walkie-Talkie is its own top-level tab (/walkie); keep a link
                here so the loopback preview is still one hop from a chat. */}
            <a
              class="hv-cfg-link"
              href={routeHref('/walkie')}
              onClick={(e) => {
                e.preventDefault();
                setSettingsOpen(false);
                navigate('/walkie');
              }}
              title="Talk to your workspace over the internal loopback"
            >
              <Icon name="walkie" size={14} />
              <span>Open Walkie-Talkie</span>
              <Icon name="chevron-right" size={12} />
            </a>
            {(effectiveAssistant || (activeThread && personaLabel(activeThread.persona))) && (
              <div class="hv-cfg-meta">
                {effectiveAssistant && <Pill mono>{effectiveAssistant}</Pill>}
                {/* The open thread's mode, read-only (#683) — see renderThread. */}
                {activeThread && personaLabel(activeThread.persona) && (
                  <Pill tone="info" title={personaHint(activeThread.persona)}>
                    {personaLabel(activeThread.persona)}
                  </Pill>
                )}
              </div>
            )}
    </div>
  );
  // Phone settings sheet: smart run defaults. Model is one tap (the models
  // this user actually ran most recently), Project is recent-first rows, and
  // the settings that almost never change — Effort, Agent, Mode, Folder and
  // the project default — fold into one Advanced line that shows their values.
  // Derived from the user's own chat list (runDefaults.ts); desktop keeps
  // `settingsBody` above unchanged.
  const running = status === 'running';
  const chipModels = recentModels(list, effectiveAssistant, models, currentModel);
  const nowSec = Math.floor(Date.now() / 1000);
  const projectRows = recentProjects(list, projectList, currentProject);
  const agentLabel =
    (cfg?.assistants ?? []).find((a) => a.id === effectiveAssistant)?.label || effectiveAssistant;
  const folderShown = active
    ? activeThread?.workdir || ''
    : ctoComposing
      ? 'project folder'
      : selectedWorkdir.value || cfg?.workdir || '';
  const modeShown = active
    ? personaLabel(activeThread?.persona) || 'Workspace'
    : newMode === 'cto'
      ? 'CTO'
      : 'Workspace';
  const advSummary = [
    efforts.length > 0 ? (effortClamped ? `${currentEffort}→${effortCap}` : currentEffort) : '',
    agentLabel,
    folderShown ? shortDir(folderShown) : '',
    modeOffered ? modeShown : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const effortField = efforts.length > 0 && (
    <label
      class="hv-cfg-field"
      title={
        effortClamped
          ? `Reasoning effort: ${currentEffort} — this assistant runs ${effortCap}`
          : `Reasoning effort: ${currentEffort}`
      }
    >
      <span class="hv-cfg-label">Effort</span>
      <select
        class="hv-cfg-select"
        value={currentEffort}
        disabled={running}
        onChange={(e) => void setActiveThreadEffort((e.target as HTMLSelectElement).value)}
        aria-label="Reasoning effort"
      >
        {efforts.map((lv) => (
          <option key={lv} value={lv}>
            {lv}
          </option>
        ))}
      </select>
      {effortClamped && (
        <span class="hv-effort-hint mono" aria-label={`Runs ${effortCap}`}>
          → {effortCap}
        </span>
      )}
    </label>
  );
  const mobileSettingsBody = (
    <div class="hv-cfg-body hv-run">
      {models.length > 0 && (
        <div class="hv-cfg-field">
          <span class="hv-cfg-label">Model</span>
          <div class="hv-run-chips" role="group" aria-label="Recent models">
            {chipModels.map((m) => (
              <button
                key={m}
                type="button"
                class={`hv-run-chip ${m === currentModel ? 'is-on' : ''}`}
                aria-pressed={m === currentModel}
                // The full id is the name; the chip drops a leading "claude-"
                // so three fit on a phone ("fable-5-2", not "claude-fa…").
                aria-label={m}
                disabled={running}
                title={running ? 'Wait for the reply to finish to switch models' : `Use ${m}`}
                onClick={() => void setActiveThreadModel(m)}
              >
                <span class="hv-run-chip-label" aria-hidden="true">
                  {m.replace(/^claude-/, '')}
                </span>
                {m === currentModel && <span aria-hidden="true">✓</span>}
              </button>
            ))}
          </div>
          {models.length > chipModels.length &&
            (modelsMore ? (
              <SearchSelect
                inline
                defaultOpen
                class="hv-cfg-select"
                ariaLabel="Chat model"
                value={currentModel}
                disabled={running}
                onChange={(v) => {
                  void setActiveThreadModel(v);
                  setModelsMore(false);
                }}
                options={models.map((m) => ({ value: m, label: m }))}
              />
            ) : (
              <button
                type="button"
                class="hv-run-more"
                data-reveals="Chat model"
                aria-expanded={false}
                disabled={running}
                onClick={() => setModelsMore(true)}
              >
                More models… <span class="hv-run-more-count">{models.length}</span>
              </button>
            ))}
        </div>
      )}
      {projectList.length > 0 && (
        <div class="hv-cfg-field">
          <span class="hv-cfg-label hv-run-label">
            Project
            <span class="hv-run-label-note">
              {!active && prefilledProject !== null && prefilledProject === currentProject
                ? 'same as last chat'
                : 'recent first'}
            </span>
          </span>
          <div class="hv-run-rows" role="group" aria-label="Recent projects">
            {projectRows.map(({ project: p, lastAt }) => {
              const on = p.id === currentProject;
              return (
                <button
                  key={p.id}
                  type="button"
                  class={`hv-run-row ${on ? 'is-on' : ''}`}
                  aria-pressed={on}
                  title={
                    active
                      ? `File this chat under ${p.name || p.id} — applies from the next turn`
                      : `File the new chat under ${p.name || p.id}`
                  }
                  onClick={() => void setActiveThreadProject(p.id)}
                >
                  <span class="hv-run-row-label">{p.name || p.id}</span>
                  <span class="hv-run-row-hint">{on ? '✓' : ago(lastAt, nowSec)}</span>
                </button>
              );
            })}
            {projectsMore ? (
              <div class="hv-run-search">
                <SearchSelect
                  inline
                  defaultOpen
                  class="hv-cfg-select"
                  ariaLabel="Project for this chat"
                  value={currentProject}
                  onChange={(v) => {
                    void setActiveThreadProject(v);
                    setProjectsMore(false);
                  }}
                  emptyLabel="No project"
                  options={[
                    ...(currentProject && !projectList.some((p) => p.id === currentProject)
                      ? [{ value: currentProject, label: currentProject }]
                      : []),
                    ...projectList.map((p) => ({ value: p.id, label: p.name || p.id })),
                  ]}
                />
              </div>
            ) : (
              <button
                type="button"
                class="hv-run-row hv-run-row-more"
                data-reveals="Project for this chat"
                aria-expanded={false}
                onClick={() => setProjectsMore(true)}
              >
                <span class="hv-run-row-label">More projects…</span>
                <span class="hv-run-row-hint">{projectList.length}</span>
              </button>
            )}
          </div>
        </div>
      )}
      {agentAlerts}
      {ttsSupported() && (
        <label class="hv-cfg-switch">
          <span class="hv-cfg-switch-text">
            <Icon name="speaker" size={14} /> Speak replies aloud
          </span>
          <input
            type="checkbox"
            role="switch"
            checked={speakReplies.value}
            onChange={(e) => setSpeakReplies((e.target as HTMLInputElement).checked)}
          />
        </label>
      )}
      <a
        class="hv-cfg-link"
        href={routeHref('/walkie')}
        onClick={(e) => {
          e.preventDefault();
          setSettingsOpen(false);
          navigate('/walkie');
        }}
        title="Talk to your workspace over the internal loopback"
      >
        <Icon name="walkie" size={14} />
        <span>Open Walkie-Talkie</span>
        <Icon name="chevron-right" size={12} />
      </a>
      <div class={`hv-adv ${advOpen ? 'is-open' : ''}`}>
        <button
          type="button"
          class="hv-adv-toggle"
          aria-expanded={advOpen}
          aria-controls="hv-adv-body"
          onClick={() => setAdvOpen((v) => !v)}
        >
          <span class="hv-adv-title">Advanced</span>
          <span class="hv-adv-summary mono">{advSummary}</span>
          <Icon name={advOpen ? 'chevron-down' : 'chevron-right'} size={12} />
        </button>
        {advOpen && (
          <div class="hv-adv-body" id="hv-adv-body">
            {effortField}
            {active && (
              <p class="hv-adv-lock">
                <span aria-hidden="true">🔒</span> Agent, mode and folder are fixed for this
                chat. Start a new chat to change them.
              </p>
            )}
            {agentPicker(true)}
            {modePicker}
            {folderPicker}
            {boundRecord && (
              <button
                type="button"
                class="hv-project-default hv-cfg-action"
                disabled={savingDefault || isProjectDefault}
                onClick={() => void saveProjectDefaults()}
                title={
                  isProjectDefault
                    ? `This is already ${boundRecord.name}'s default`
                    : `Make this ${boundRecord.name}'s default agent, model and effort`
                }
              >
                {savedDefault
                  ? 'Saved'
                  : isProjectDefault
                    ? 'Project default'
                    : 'Set as project default'}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
  // One-line summary on the settings button so the current model is visible
  // without opening the panel (desktop only — phones show just the icon).
  // Both side panes folded = focus mode (drives the header toggle's state).
  const focusMode = chatsCollapsed && railCollapsed.value;
  const settingsSummary = [currentModel, efforts.length > 0 ? currentEffort : '']
    .filter(Boolean)
    .join(' · ');

  return (
    // The inline column template implements the draggable sidebar splitter —
    // only set on desktop so it can't override the mobile slide-over layout.
    <div
      ref={rootRef}
      class={`route route-hypervisor ${splitDragging ? 'hv-split-dragging' : ''}`}
      data-sidebar-open={sidebarOpen ? 'true' : 'false'}
      data-chats-collapsed={!isMobile && chatsCollapsed ? 'true' : 'false'}
      data-chat-wide={wideChat.value ? 'true' : 'false'}
      style={
        !isMobile
          ? {
              gridTemplateColumns: chatGridTemplate({
                sidebarW,
                sidebarCollapsed: chatsCollapsed,
                brief: !briefShown ? 'none' : briefCollapsed ? 'collapsed' : 'expanded',
              }),
            }
          : undefined
      }
    >
      <div class="hv-scrim" onClick={() => setSidebarOpen(false)} aria-hidden="true" />

      <aside class="hv-sidebar">
        <div class="hv-sidebar-head">
          <span class="hv-eyebrow">Chats</span>
          <div class="hv-sidebar-head-actions">
            <Button
              size="sm"
              variant="primary"
              onClick={() => {
                navigate('/hypervisor');
                setSidebarOpen(false);
              }}
              title="Start a new chat"
            >
              <Icon name="plus" size={12} /> New
            </Button>
            {!isMobile && (
              <button
                type="button"
                class="hv-sidebar-collapse"
                onClick={() => setChatsCollapsed(true)}
                title="Collapse chats"
                aria-label="Collapse chats"
              >
                <Icon name="chevron-left" size={14} />
              </button>
            )}
            <button
              type="button"
              class="hv-sidebar-close"
              onClick={() => setSidebarOpen(false)}
              title="Close"
              aria-label="Close chats"
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </div>

        {/* Default to just the chats in play; older ones live under Past so the
            list stays short. Split is derived (chatTabs.ts), not a stored flag. */}
        <nav class="hv-tabs" role="tablist" aria-label="Chats filter">
          <button
            type="button"
            role="tab"
            aria-selected={chatTab === 'active'}
            class={`hv-tab ${chatTab === 'active' ? 'hv-tab-active' : ''}`}
            onClick={() => setChatTab('active')}
          >
            Active
            {activeThreads.length > 0 && <span class="hv-tab-count">{activeThreads.length}</span>}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={chatTab === 'past'}
            class={`hv-tab ${chatTab === 'past' ? 'hv-tab-active' : ''}`}
            onClick={() => setChatTab('past')}
          >
            Past
            {pastThreads.length > 0 && <span class="hv-tab-count">{pastThreads.length}</span>}
          </button>
        </nav>

        {/* Mode filter (#683). CTO threads live in THIS list now, so the chip
            row exists only to narrow it — never to hide anything by default.
            Rendered only once the workspace actually holds more than one mode,
            so a workspace that has never started a CTO chat is unchanged. */}
        {showModeChips && (
          <div class="hv-modes" role="group" aria-label="Filter chats by mode">
            {(
              [
                ['all', 'All'],
                ['default', 'Workspace'],
                ['cto', 'CTO'],
              ] as [ThreadModeFilter, string][]
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                class={`hv-mode-chip ${modeFilter === value ? 'hv-mode-chip-on' : ''}`}
                aria-pressed={modeFilter === value}
                onClick={() => setModeFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>
        )}

        {/* Which CLI agent a new chat uses — any enabled assistant. The chat is
            a clean layer over the agent the user already configures. */}
        {!isMobile && (
          <>
            {agentPicker(false, agentAlerts)}
            {modePicker}
            {folderPicker}
          </>
        )}

        <div class="hv-thread-list">
          {!threadsReady && shown.length === 0 ? (
            <ThreadListSkeleton count={5} />
          ) : shown.length === 0 ? (
            <p class="hv-thread-empty">
              {chatTab === 'active' ? 'No active chats — start one with New.' : 'No past chats.'}
            </p>
          ) : null}
          {flatList
            ? shown.map(renderThread)
            : groups.map((g) => {
                // Pulse + unseen delta (#683), off the AI CTO rail's cards and
                // onto the headers that replaced them. Both read straight off
                // the registry record the list endpoint already returns.
                const pulse = pulseOf(g.project);
                const unseen = hasUnseenActivity(g.project);
                const label = pulseLabel(pulse, unseen);
                return (
                  <section key={g.id || '_none'} class="hv-thread-group">
                    <h3 class="hv-thread-group-head">
                      <Icon name={g.id ? 'cto' : 'chat'} size={11} />
                      <span class="hv-thread-group-name">{g.label}</span>
                      {label && (
                        <span class="hv-group-pulse" title={label}>
                          {pulse.running > 0 && (
                            <span class="cto-dot cto-dot-running" aria-hidden="true" />
                          )}
                          {pulse.waiting > 0 && (
                            <span class="cto-dot cto-dot-waiting" aria-hidden="true" />
                          )}
                          {unseen && (
                            <span class="hv-group-unseen" aria-hidden="true" />
                          )}
                          <span class="sr-only">{label}</span>
                        </span>
                      )}
                      <span class="hv-tab-count">{g.threads.length}</span>
                    </h3>
                    {g.threads.map(renderThread)}
                  </section>
                );
              })}
        </div>

        {/* Recently deleted — a collapsible trash so an accidental delete is
            recoverable (issue #260). Soft-deleted threads keep their files;
            Restore clears the tombstone. GC hard-purges old ones server-side. */}
        <div class={`hv-trash ${trashOpen ? 'hv-trash-open' : ''}`}>
          <button
            type="button"
            class="hv-trash-toggle"
            aria-expanded={trashOpen}
            onClick={() => setTrashOpen((v) => !v)}
          >
            <Icon name={trashOpen ? 'chevron-down' : 'chevron-right'} size={12} />
            <span>Recently deleted</span>
            {deletedThreads.value.length > 0 && (
              <span class="hv-tab-count">{deletedThreads.value.length}</span>
            )}
          </button>
          {trashOpen && (
            <div class="hv-trash-list">
              {deletedLoading.value && deletedThreads.value.length === 0 ? (
                <ThreadListSkeleton count={2} label="Loading deleted chats…" />
              ) : deletedThreads.value.length === 0 ? (
                <p class="hv-thread-empty">Nothing here.</p>
              ) : null}
              {deletedThreads.value.map((t) => (
                <div key={t.id} class="hv-thread hv-thread-deleted">
                  <span class="hv-thread-open hv-thread-open-static" title={t.title}>
                    <span class="hv-dot hv-dot-deleted" aria-hidden="true" />
                    <span class="hv-thread-body">
                      <span class="hv-thread-title">{t.title || 'New chat'}</span>
                      <span class="hv-thread-agent">{t.assistant}</span>
                    </span>
                  </span>
                  <button
                    type="button"
                    class="hv-thread-restore"
                    title="Restore chat"
                    onClick={() => void reviveThread(t.id)}
                  >
                    Restore
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </aside>

      {!isMobile && (
        <div
          class="hv-split-handle"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize sidebar — drag, arrow keys, or double-click to reset"
          aria-valuenow={Math.round(sidebarW)}
          aria-valuemin={SIDEBAR_W_MIN}
          aria-valuemax={SIDEBAR_W_MAX}
          tabIndex={0}
          title="Drag to resize · double-click to reset"
          onPointerDown={onSplitPointerDown}
          onPointerMove={onSplitPointerMove}
          onPointerUp={onSplitPointerUp}
          onPointerCancel={onSplitPointerUp}
          onDblClick={resetSplit}
          onKeyDown={(e: KeyboardEvent) => {
            if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
            e.preventDefault();
            const next = clampSidebarW(sidebarW + (e.key === 'ArrowLeft' ? -16 : 16));
            setSidebarW(next);
            persistSidebarW(next);
          }}
        />
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        title="Delete this chat?"
        body="You can restore it from Recently deleted."
        confirmLabel="Delete"
        destructive
        onConfirm={() => {
          const t = pendingDelete;
          setPendingDelete(null);
          if (!t) return;
          // If we're deleting the open thread, drop back to the new-chat URL so
          // the route doesn't try to re-open a now-missing id.
          if (active === t.id) navigate('/hypervisor');
          void removeThread(t.id);
        }}
        onCancel={() => setPendingDelete(null)}
      />

      <section class="hv-main">
        <header class="hv-topbar">
          {(isMobile || chatsCollapsed) && (
            <button
              type="button"
              class="hv-topbar-menu"
              onClick={() => (isMobile ? setSidebarOpen((v) => !v) : setChatsCollapsed(false))}
              title={isMobile ? 'Chats' : 'Show chats'}
              aria-label={isMobile ? `Chats (${list.length})` : `Show chats (${list.length})`}
            >
              <Icon name="chat" size={15} />
              <span class="hv-topbar-menu-label">Chats</span>
              {list.length > 0 && <span class="hv-topbar-menu-count">{list.length}</span>}
            </button>
          )}
          {active && status && (
            <span
              // Same class as the chat's row in the list, so the header dot
              // blinks exactly when the list's does (#1124).
              class={`hv-dot hv-dot-${status}`}
              title={statusLabel(status as ThreadStatus)}
              role="img"
              aria-label={`Status: ${statusLabel(status as ThreadStatus)}`}
            />
          )}
          <span class="hv-topbar-title">
            {activeThread ? activeThread.title || 'Chat' : 'Kube-Coder'}
          </span>
          <div class="hv-topbar-meta">
            {/* Context-window + prompt-cache gauge for the latest turn (#946);
                refreshed by the thread poll after every turn. */}
            {activeThread?.context_gauge && (
              <ContextGauge gauge={activeThread.context_gauge} compact={isMobile} />
            )}
            {/* On a phone the brief is a bottom sheet rather than a third
                column — same treatment the AI CTO page used (#683). */}
            {isMobile && briefShown && (
              <button
                type="button"
                class="hv-brief-toggle"
                onClick={() => setBriefSheetOpen(true)}
                title="Project brief"
                aria-label="Open project brief"
              >
                <Icon name="mission" size={15} />
                Brief
              </button>
            )}
            {/* Focus: fold BOTH side panes (the app rail → icon strip, Chats →
                header badge) in one click, or bring them both back. */}
            {!isMobile && (
              <button
                type="button"
                class={`hv-cfg-btn hv-help-btn ${focusMode ? 'is-open' : ''}`}
                onClick={() => {
                  const next = !focusMode;
                  railCollapsed.value = next;
                  setChatsCollapsed(next);
                }}
                aria-pressed={focusMode}
                aria-label={focusMode ? 'Show side panels' : 'Focus on the chat'}
                title={focusMode ? 'Show side panels' : 'Focus — collapse the side panels'}
              >
                <Icon name={focusMode ? 'fullscreen-exit' : 'fullscreen'} size={15} />
              </button>
            )}
            <button
              type="button"
              class="hv-cfg-btn hv-help-btn"
              onClick={() => setGuideOpen(true)}
              aria-label="How Chat works"
              title="How Chat works"
            >
              <Icon name="info" size={15} />
            </button>
            <button
              ref={settingsBtnRef}
              type="button"
              class={`hv-cfg-btn ${settingsOpen ? 'is-open' : ''}`}
              onClick={() => setSettingsOpen((v) => !v)}
              aria-expanded={settingsOpen}
              aria-haspopup="dialog"
              aria-label="Chat settings"
              title="Chat settings — model, effort, project, voice"
            >
              <Icon name="settings" size={15} />
              {!isMobile && settingsSummary && <span class="hv-cfg-btn-summary mono">{settingsSummary}</span>}
            </button>
          </div>
        </header>
        {settingsOpen && !isMobile && (
          <div ref={settingsPanelRef} class="hv-cfg-panel" role="dialog" aria-label="Chat settings">
            {settingsBody}
          </div>
        )}
        {isMobile && (
          <BottomSheet open={settingsOpen} onClose={() => setSettingsOpen(false)} title="Chat settings">
            {mobileSettingsBody}
          </BottomSheet>
        )}

        {configError.value && <div class="hv-banner hv-banner-error">{configError.value}</div>}

        <Modal open={guideOpen} onClose={() => setGuideOpen(false)} label="How Chat works" width={620} class="hv-guide-modal">
          <GuidePanel
            title="How Chat works"
            defaultOpen
            intro="Chat is a conversation layer over your workspace's coding agents (internally: the Hypervisor). Every chat is a real agent session (Claude, OpenCode, …) that reads your live workspace and acts on it through the same tools you use — not a sandboxed toy. Use Chat when you want to talk something through; use Builds when you want to hand off a job and walk away."
            steps={[
              {
                title: 'Pick an agent, then New',
                body: 'Choose the CLI agent (plus model and starting folder) in the left sidebar, then start a chat with New.',
              },
              {
                title: 'Ask or instruct',
                body: 'Ask about your workspace or hand it a task — it reads live state (files, git, running apps) and acts on it.',
              },
              {
                title: 'Watch it work',
                body: 'The dot beside the title pulses while it works. Switch the model from the ⚙ settings button mid-thread; the change lands on the next turn.',
              },
              {
                title: 'Everything persists',
                body: 'Chats are saved under Active and Past. Rename, delete, or restore them from Recently deleted anytime.',
              },
            ]}
            scenarios={[
              { prompt: 'What is running on this workspace right now?', outcome: 'lists the live loopback ports and apps' },
              { prompt: 'Clone imran31415/pool-hall and run its tests', outcome: 'clones, installs, runs, and reports back' },
              { prompt: 'Open a PR for the change on my branch', outcome: 'pushes and opens a GitHub PR with gh' },
            ]}
          />
          <div class="hv-guide-modal-foot">
            <Button variant="primary" onClick={() => setGuideOpen(false)}>
              Got it
            </Button>
          </div>
        </Modal>

        {/* The AI CTO's opening beat (#683). Handed to <Chat> rather than
            rendered above it so opener, chips and composer land in the
            transcript's centring slot and read as one hero (#500); Chat shows
            it only while the thread is empty. Only for a chat being composed
            in CTO mode — an open thread has a transcript, and a plain new chat
            keeps Chat's own hero. */}
        {ctoComposing ? (
          <Chat
            hideEmptyState
            welcome={
              <CtoWelcome
                projectName={
                  projectList.find((p) => p.id === selectedProject.value)?.name ?? null
                }
                firstWin={firstWin}
              />
            }
          />
        ) : (
          <Chat
            loading={
              enteredBareRef.current &&
              !threadsReady &&
              !configError.value &&
              !active &&
              !firstWin &&
              !skipPrefillRef.current
            }
          />
        )}
      </section>

      {/* The deterministic project brief (#466), no longer a property of the
          AI CTO page: any chat filed into a project gets it. Zero LLM calls —
          the server aggregates it — so it stays useful while the chat is idle.
          Collapses to a thin edge tab; the choice persists per browser. */}
      {!isMobile &&
        briefShown &&
        (briefCollapsed ? (
          <BriefTab onExpand={toggleBrief} />
        ) : (
          <BriefPanel onCollapse={toggleBrief} />
        ))}

      {isMobile && briefShown && (
        <BottomSheet
          open={briefSheetOpen}
          onClose={() => setBriefSheetOpen(false)}
          title="Project brief"
          initialSnap="full"
        >
          <BriefPanel />
        </BottomSheet>
      )}
    </div>
  );
}
