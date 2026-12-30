import type { ComponentType } from 'preact';
import { Suspense } from 'preact/compat';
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
import { lazyRoute } from '../util/chunkReload';
import { RouteErrorBoundary } from '../components/RouteErrorBoundary';
import './Shell.css';

// Routes are code-split: each becomes its own chunk fetched on first visit, so
// route-only heavy deps (D3 in Memory, marked/DOMPurify in Docs) stay out of
// the initial bundle. `MoreSheet` stays eager — it's tiny and lives inside the
// always-mounted BottomSheet. See issue #101. lazyRoute reloads the page once
// when a chunk is gone after a redeploy, instead of leaving the route blank
// (#1141).
const TasksRoute = lazyRoute(() => import('./tasks/index').then((m) => m.TasksRoute));
const PullsRoute = lazyRoute(() => import('./pulls/index').then((m) => m.PullsRoute));
const DesktopRoute = lazyRoute(() => import('./desktop/index').then((m) => m.DesktopRoute));
const CtoRoute = lazyRoute(() => import('./cto/index').then((m) => m.CtoRoute));
// One page for three paths: `/mission` is its workspace view, `/board` and
// its alias `/factory` a Factory source. The page reads the path itself.
const FactoryRoute = lazyRoute(() => import('./factory/index').then((m) => m.FactoryRoute));
const FeedRoute = lazyRoute(() => import('./feed/index').then((m) => m.FeedRoute));
const HypervisorRoute = lazyRoute(() => import('./hypervisor/index').then((m) => m.HypervisorRoute));
const WalkieRoute = lazyRoute(() => import('./walkie/index').then((m) => m.WalkieRoute));
const MemoryRoute = lazyRoute(() => import('./memory/index').then((m) => m.MemoryRoute));
const TriggersRoute = lazyRoute(() => import('./triggers/index').then((m) => m.TriggersRoute));
const FilesRoute = lazyRoute(() => import('./files/index').then((m) => m.FilesRoute));
const SettingsRoute = lazyRoute(() => import('./settings/index').then((m) => m.SettingsRoute));
const DocsRoute = lazyRoute(() => import('./docs/index').then((m) => m.DocsRoute));
const AppsRoute = lazyRoute(() => import('./apps/index').then((m) => m.AppsRoute));
const SkillsRoute = lazyRoute(() => import('./skills/index').then((m) => m.SkillsRoute));
const SecurityRoute = lazyRoute(() => import('./security/index').then((m) => m.SecurityRoute));
const UsageRoute = lazyRoute(() => import('./usage/index').then((m) => m.UsageRoute));

const ROUTE_COMPONENTS: Record<string, ComponentType> = {
  '/tasks': TasksRoute,
  '/pulls': PullsRoute,
  '/desktop': DesktopRoute,
  '/mission': FactoryRoute,
  '/cto': CtoRoute,
  '/board': FactoryRoute,
  '/factory': FactoryRoute,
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
  '/usage': UsageRoute,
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
            <RouteErrorBoundary key={route.path}>
              <Suspense fallback={<div class="route-loading" aria-busy="true" aria-label="Loading…" />}>
                <RouteComponent />
              </Suspense>
            </RouteErrorBoundary>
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
