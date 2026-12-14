import type { ComponentType } from 'preact';
import { lazy, Suspense } from 'preact/compat';
import { useEffect } from 'preact/hooks';
import { currentPath, matchRoute, navigate, HOME_PATH } from '../store/router';
import { paletteOpen, sheetOpen } from '../store/ui';
import { useShortcut } from '../hooks/useShortcut';
import { useKeyboardInset } from '../hooks/useKeyboardInset';
import { Topbar } from '../components/Topbar';
import { Rail } from '../components/Rail';
import { BottomNav } from '../components/BottomNav';
import { CommandPalette } from '../components/CommandPalette';
import { ToastRack } from '../components/Toast';
import { BottomSheet } from '../components/BottomSheet';
import { ShortcutsHelp } from '../components/ShortcutsHelp';
import { Onboarding } from '../components/Onboarding';
import { MoreSheet } from './more/index';
import { waitingTasks } from '../components/WaitingBadge';
import { handleFileLinkClick } from '../util/fileLinks';
import './Shell.css';

// Routes are code-split: each becomes its own chunk fetched on first visit, so
// route-only heavy deps (D3 in Memory, marked/DOMPurify in Docs) stay out of
// the initial bundle. `MoreSheet` stays eager — it's tiny and lives inside the
// always-mounted BottomSheet. See issue #101.
const TasksRoute = lazy<ComponentType>(() => import('./tasks/index').then((m) => ({ default: m.TasksRoute })));
const DesktopRoute = lazy<ComponentType>(() => import('./desktop/index').then((m) => ({ default: m.DesktopRoute })));
const MissionRoute = lazy<ComponentType>(() => import('./mission/index').then((m) => ({ default: m.MissionRoute })));
const CtoRoute = lazy<ComponentType>(() => import('./cto/index').then((m) => ({ default: m.CtoRoute })));
const BoardRoute = lazy<ComponentType>(() => import('./board/index').then((m) => ({ default: m.BoardRoute })));
const FeedRoute = lazy<ComponentType>(() => import('./feed/index').then((m) => ({ default: m.FeedRoute })));
const HypervisorRoute = lazy<ComponentType>(() => import('./hypervisor/index').then((m) => ({ default: m.HypervisorRoute })));
const WalkieRoute = lazy<ComponentType>(() => import('./walkie/index').then((m) => ({ default: m.WalkieRoute })));
const MemoryRoute = lazy<ComponentType>(() => import('./memory/index').then((m) => ({ default: m.MemoryRoute })));
const TriggersRoute = lazy<ComponentType>(() => import('./triggers/index').then((m) => ({ default: m.TriggersRoute })));
const FilesRoute = lazy<ComponentType>(() => import('./files/index').then((m) => ({ default: m.FilesRoute })));
const SettingsRoute = lazy<ComponentType>(() => import('./settings/index').then((m) => ({ default: m.SettingsRoute })));
const DocsRoute = lazy<ComponentType>(() => import('./docs/index').then((m) => ({ default: m.DocsRoute })));
const AppsRoute = lazy<ComponentType>(() => import('./apps/index').then((m) => ({ default: m.AppsRoute })));
const SkillsRoute = lazy<ComponentType>(() => import('./skills/index').then((m) => ({ default: m.SkillsRoute })));
const SecurityRoute = lazy<ComponentType>(() => import('./security/index').then((m) => ({ default: m.SecurityRoute })));

const ROUTE_COMPONENTS: Record<string, ComponentType> = {
  '/tasks': TasksRoute,
  '/desktop': DesktopRoute,
  '/mission': MissionRoute,
  '/cto': CtoRoute,
  '/board': BoardRoute,
  '/factory': BoardRoute,
  '/feed': FeedRoute,
  '/hypervisor': HypervisorRoute,
  '/walkie': WalkieRoute,
  '/memory': MemoryRoute,
  '/skills': SkillsRoute,
  '/apps': AppsRoute,
  '/security': SecurityRoute,
  '/triggers': TriggersRoute,
  '/files': FilesRoute,
  '/docs': DocsRoute,
  '/settings': SettingsRoute,
};

export function Shell() {
  const route = matchRoute(currentPath.value);
  const RouteComponent: ComponentType = ROUTE_COMPONENTS[route.path] ?? ROUTE_COMPONENTS[HOME_PATH];

  // A bare visit (`/`, or `/oauth/`) lands on Chat. Rewrite the URL to the
  // home route itself rather than rendering Chat at `/`, so the chat page's
  // URL-driven thread logic (restore last chat on a bare /hypervisor, deep
  // links, back/forward) sees the path it is written against.
  useEffect(() => {
    if (currentPath.value === '/' || currentPath.value === '') navigate(HOME_PATH, true);
  }, [currentPath.value]);

  // Workspace-path links in rendered markdown (Chat, Feed, scan reports) open
  // the Files page in-app (#940). One listener covers every surface.
  useEffect(() => {
    document.addEventListener('click', handleFileLinkClick);
    return () => document.removeEventListener('click', handleFileLinkClick);
  }, []);

  // Cmd-K / Ctrl-K toggles the palette globally.
  useShortcut({ key: 'k', meta: true, allowInInput: true }, (e) => {
    e.preventDefault();
    paletteOpen.value = !paletteOpen.value;
  });
  // `?` is wired inside ShortcutsHelp itself.

  // Track the on-screen keyboard so mobile chat composers sit flush against it
  // (toggles html[data-keyboard-open]). No-op on desktop / browsers without
  // visualViewport.
  useKeyboardInset();

  // Set the document title from the active route AND prepend a (N) prefix
  // when tasks are paused waiting for human input. Tab-bar visibility of the
  // waiting count is the biggest single UX win for async Claude workflows —
  // users routinely walk away while a task chews, and the title is the only
  // surface that survives a backgrounded tab.
  const waitingCount = waitingTasks.value.length;
  useEffect(() => {
    const base = `${route.title} · kube-coder`;
    document.title = waitingCount > 0 ? `(${waitingCount}) ${base}` : base;
  }, [route.title, waitingCount]);

  return (
    <div class="app-shell" data-active-route={route.path}>
      {/* The Shell chrome lives inside `.app-content` so an open modal — a
          sibling below — can mark it `inert` without disabling itself. */}
      <div class="app-content">
        <Topbar />
        <div class="app-body">
          <Rail />
          <main class="app-main" tabIndex={-1}>
            <Suspense fallback={<div class="route-loading" aria-busy="true" aria-label="Loading…" />}>
              <RouteComponent />
            </Suspense>
          </main>
        </div>
        <BottomNav />
      </div>
      <CommandPalette />
      <ShortcutsHelp />
      <Onboarding />
      <ToastRack />
      <BottomSheet
        open={sheetOpen.value === 'more'}
        onClose={() => (sheetOpen.value = null)}
        title="Workspace"
        initialSnap="full"
      >
        <MoreSheet />
      </BottomSheet>
    </div>
  );
}
