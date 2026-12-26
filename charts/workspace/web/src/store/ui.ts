import { signal, effect } from '@preact/signals';

export type Theme = 'system' | 'dark' | 'light';
export type Density = 'comfortable' | 'compact';
/**
 * Visual skin (#1119) — a separate axis from `Theme`. Several call sites treat
 * theme as a light/dark binary (the topbar toggle, the More sheet and the
 * command palette flip light ↔ dark), so the 90s Retro look is not a third
 * theme: it is its own setting, mirrored onto `<html data-skin="retro">`.
 * Retro has a single palette, so while it is on the light/dark toggles hide.
 */
export type Skin = 'default' | 'retro';

/**
 * What a browser with no saved skin gets. The Slate look keeps the id
 * 'default' from when it was the default: that is the value already saved in
 * browsers whose owner should stay on it.
 */
export const DEFAULT_SKIN: Skin = 'retro';

interface PersistedPrefs {
  theme: Theme;
  density: Density;
  skin: Skin;
  railCollapsed: boolean;
  masterCollapsed: boolean;
}

const STORAGE_KEY = 'kube-coder.ui';

function loadPrefs(): PersistedPrefs {
  const fallback: PersistedPrefs = {
    theme: 'system',
    density: 'comfortable',
    skin: DEFAULT_SKIN,
    // Default-expanded rail so the dashboard opens with readable text labels
    // (Desktop, Build, Memory, …) next to each icon — new users shouldn't
    // have to hover for tooltips or discover the toggle to learn what the
    // nav does. The chevron at the bottom of the rail still collapses it to
    // an icon-only strip in one click, and that choice persists for users
    // who prefer the compact rail.
    railCollapsed: false,
    masterCollapsed: false,
  };
  if (typeof localStorage === 'undefined') return fallback;
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<PersistedPrefs>;
    return {
      theme: parsed.theme === 'dark' || parsed.theme === 'light' ? parsed.theme : 'system',
      density: parsed.density === 'compact' ? 'compact' : 'comfortable',
      // Anything but a known skin (a typo, a skin from a newer build that was
      // rolled back) gets the default look rather than a blank one.
      skin: parsed.skin === 'default' || parsed.skin === 'retro' ? parsed.skin : DEFAULT_SKIN,
      railCollapsed: parsed.railCollapsed === true,
      masterCollapsed: parsed.masterCollapsed === true,
    };
  } catch {
    return fallback;
  }
}

const initial = loadPrefs();

export const theme = signal<Theme>(initial.theme);
export const density = signal<Density>(initial.density);
export const skin = signal<Skin>(initial.skin);

/** Collapses the left navigation rail to an icon-only strip on desktop. */
export const railCollapsed = signal<boolean>(initial.railCollapsed);

// Per-group disclosure state for the rail (#267). Stored under its own
// versioned key (not kube-coder.ui) so the group schema can evolve without
// migrating the main prefs blob. Holds *collapsed* group ids.
//
// v2: the rail collapsed to two top-level entries — Chat and a single
// Workspace disclosure — so the only collapsible group id is 'workspace'.
// v1 held ids for the old three-group rail ('mission' | 'workspace' |
// 'knowledge'), where 'workspace' meant what is now the Machine section; its
// values mean nothing to the new rail, so it is dropped rather than
// reinterpreted (a v1 `['workspace']` would otherwise collapse the wrong
// thing, and a v1 `[]` would pin the new Workspace open for someone who only
// ever expanded the old Machine group).
const RAIL_GROUPS_KEY = 'kc.rail.groups.v2';
const LEGACY_RAIL_GROUPS_KEYS = ['kc.rail.groups.v1'];

/** Ids the rail can collapse. Anything else in storage is ignored. */
export const RAIL_GROUP_IDS = ['workspace'];

/**
 * Groups that start collapsed in a browser that has never set a preference.
 *
 * The rail then rests at two rows — Chat and Workspace — instead of sixteen.
 * Workspace auto-reveals while you stand on one of its routes (see
 * `autoExpandedGroup`), so collapsing it costs a click to browse, never your
 * place. Every route still exists and every deep link still resolves; this is
 * disclosure state only.
 */
export const DEFAULT_COLLAPSED_GROUPS = ['workspace'];

export function loadCollapsedGroups(): string[] {
  if (typeof localStorage === 'undefined') return [...DEFAULT_COLLAPSED_GROUPS];
  try {
    for (const k of LEGACY_RAIL_GROUPS_KEYS) localStorage.removeItem(k);
    const raw = localStorage.getItem(RAIL_GROUPS_KEY);
    // Distinguish "never set" from "set to empty". A user who deliberately
    // expanded Workspace has a stored `[]`, and must keep it — only a
    // browser with no stored key inherits the default.
    if (raw === null) return [...DEFAULT_COLLAPSED_GROUPS];
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed)
      ? parsed.filter((v): v is string => typeof v === 'string' && RAIL_GROUP_IDS.includes(v))
      : [...DEFAULT_COLLAPSED_GROUPS];
  } catch {
    return [...DEFAULT_COLLAPSED_GROUPS];
  }
}

/** Ids of rail nav groups the user has collapsed. Persisted. */
export const collapsedRailGroups = signal<string[]>(loadCollapsedGroups());

/**
 * The group auto-revealed because the active route lives inside it.
 *
 * Deliberately NOT persisted and deliberately separate from
 * `collapsedRailGroups`: navigating to /memory should show you where you are,
 * but it should not silently re-expand Workspace forever. Otherwise the
 * two-row default erodes to sixteen within a session or two and this whole
 * change delivers nothing durable. Only an explicit chevron click — which goes
 * through `toggleRailGroup` — is remembered.
 */
export const autoExpandedGroup = signal<string | null>(null);

/** True when `id` should render expanded: not collapsed, or transiently open. */
export function isRailGroupExpanded(id: string): boolean {
  return !collapsedRailGroups.value.includes(id) || autoExpandedGroup.value === id;
}

export function toggleRailGroup(id: string) {
  const cur = collapsedRailGroups.value;
  // An explicit toggle is the user's real preference, so it also clears the
  // transient reveal — otherwise collapsing the group you're standing in
  // would appear to do nothing.
  if (autoExpandedGroup.value === id) autoExpandedGroup.value = null;
  collapsedRailGroups.value = cur.includes(id) ? cur.filter((g) => g !== id) : [...cur, id];
}

/**
 * Transiently reveal the group containing the active route (never persisted).
 * Pass null when the active route belongs to no group, so the previous
 * reveal is cleared rather than left standing.
 */
export function expandRailGroup(id: string | null) {
  if (autoExpandedGroup.value !== id) autoExpandedGroup.value = id;
}

if (typeof localStorage !== 'undefined') {
  effect(() => {
    try {
      localStorage.setItem(RAIL_GROUPS_KEY, JSON.stringify(collapsedRailGroups.value));
    } catch {
      // localStorage may be unavailable; skip persistence.
    }
  });
}
/** Hides the master task list so the detail pane takes the full width. */
export const masterCollapsed = signal<boolean>(initial.masterCollapsed);
/** Transient — Preview tab full-screen mode. Not persisted; resets on reload. */
export const previewFullscreen = signal<boolean>(false);

// Overlay state — only one of {drawer, sheet, palette} should be visible at a time.
export const drawerOpen = signal<DrawerKey | null>(null);
export const sheetOpen = signal<SheetKey | null>(null);
export const paletteOpen = signal(false);

export type DrawerKey = 'settings' | 'files' | 'github' | 'metrics' | 'new-task' | 'memory-edit' | 'trigger-edit' | 'desktop-edit';
export type SheetKey = 'task-detail' | 'memory-detail' | 'skill-detail' | 'trigger-detail' | 'new-task' | 'more';

export interface Toast {
  id: string;
  message: string;
  kind: 'info' | 'success' | 'warn' | 'danger';
  /** ms; 0 = sticky */
  ttl: number;
}
export const toasts = signal<Toast[]>([]);

let toastSeq = 0;
export function pushToast(message: string, opts: Partial<Omit<Toast, 'id' | 'message'>> = {}) {
  const id = `t${++toastSeq}`;
  const toast: Toast = {
    id,
    message,
    kind: opts.kind ?? 'info',
    ttl: opts.ttl ?? 3500,
  };
  toasts.value = [...toasts.value, toast];
  if (toast.ttl > 0) {
    setTimeout(() => dismissToast(id), toast.ttl);
  }
  return id;
}

export function dismissToast(id: string) {
  toasts.value = toasts.value.filter((t) => t.id !== id);
}

// Persistence — single effect saves all persisted fields when any change.
if (typeof localStorage !== 'undefined') {
  effect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        theme: theme.value,
        density: density.value,
        skin: skin.value,
        railCollapsed: railCollapsed.value,
        masterCollapsed: masterCollapsed.value,
      }));
    } catch {
      // localStorage may be unavailable (Safari private mode, quota); silently skip.
    }
  });
}

/** Browser-chrome colour while the Retro skin is on: the desk behind the windows. */
export const RETRO_THEME_COLOR = '#34446a';

/** The Geist stylesheet only the Slate skin uses (Retro sticks to system fonts). */
export const WEB_FONT_HREF =
  'https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700&family=Geist+Mono:wght@400;500&display=swap';

/**
 * Point every `<meta name="theme-color">` at the skin's colour. index.html
 * ships the Slate values (one per colour scheme); Retro overrides both and the
 * Slate skin gets the originals back, which are kept in `data-default`.
 */
function applyThemeColor(skinValue: Skin) {
  for (const meta of document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')) {
    if (!meta.dataset.default) meta.dataset.default = meta.content;
    meta.content = skinValue === 'retro' ? RETRO_THEME_COLOR : meta.dataset.default;
  }
}

/**
 * Load the Geist web font for the Slate skin only. Retro never fetches it:
 * the stylesheet is added the first time the Slate skin is shown, so a
 * browser that boots straight into Retro makes no font request at all.
 */
function applyWebFont(skinValue: Skin) {
  if (skinValue === 'retro' || document.getElementById('kc-web-font')) return;
  const link = document.createElement('link');
  link.id = 'kc-web-font';
  link.rel = 'stylesheet';
  link.href = WEB_FONT_HREF;
  document.head.appendChild(link);
}

// Apply theme + density + skin to <html> so CSS can react via attribute selectors.
export function applyDocumentAttrs(themeValue: Theme, densityValue: Density, skinValue: Skin = 'default') {
  const html = document.documentElement;
  if (themeValue === 'system') {
    html.removeAttribute('data-theme');
  } else {
    html.setAttribute('data-theme', themeValue);
  }
  html.setAttribute('data-density', densityValue);
  if (skinValue === 'retro') {
    html.setAttribute('data-skin', 'retro');
  } else {
    html.removeAttribute('data-skin');
  }
  applyThemeColor(skinValue);
  applyWebFont(skinValue);
}

if (typeof document !== 'undefined') {
  effect(() => {
    applyDocumentAttrs(theme.value, density.value, skin.value);
  });
}
