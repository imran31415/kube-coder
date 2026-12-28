import type { JSX } from 'preact';
import { skin } from '../store/ui';
import { retroIconRuns } from './retroIcons';

/** Minimal icon system — single-color stroke icons, 16px default.
 *  Inline so we don't ship an icon font/package.
 *  Stroke uses `currentColor`; size via the `size` prop.
 *
 *  Under the Retro skin (#1119) a name with a pixel drawing in retroIcons.ts
 *  renders that instead: a full-colour 16x16 icon that keeps its colours on a
 *  selected (navy) row. Names without one keep the stroke icon.
 */
export type IconName =
  | 'tasks'
  | 'memory'
  | 'skills'
  | 'triggers'
  | 'files'
  | 'settings'
  | 'docs'
  | 'search'
  | 'more'
  | 'close'
  | 'check'
  | 'sun'
  | 'moon'
  | 'plus'
  | 'play'
  | 'kill'
  | 'github'
  | 'chevron-right'
  | 'chevron-left'
  | 'chevron-down'
  | 'fullscreen'
  | 'fullscreen-exit'
  | 'expand'
  | 'collapse'
  | 'width'
  | 'inbox'
  | 'chat'
  | 'terminal'
  | 'link'
  | 'unlink'
  | 'download'
  | 'upload'
  | 'arrow-up'
  | 'copy'
  | 'apps'
  | 'image'
  | 'trash'
  | 'pencil'
  | 'info'
  | 'hypervisor'
  | 'walkie'
  | 'mic'
  | 'speaker'
  | 'desktop'
  | 'mission'
  | 'cto'
  | 'board'
  | 'pulls'
  | 'usage'
  | 'feed'
  | 'chevron-up'
  | 'workspace'
  // Names a place gives its icon so the Retro skin can draw it differently.
  // In the Slate skin each one is the stroke icon noted beside it.
  | 'security' // inbox
  | 'sidebar-collapse' // chevron-left
  | 'sidebar-expand' // chevron-right
  | 'disclosure-open' // chevron-down
  | 'disclosure-closed'; // chevron-right

type Alias = 'security' | 'sidebar-collapse' | 'sidebar-expand' | 'disclosure-open' | 'disclosure-closed';

const BASE: Record<Exclude<IconName, Alias>, JSX.Element> = {
  tasks: (
    <>
      <path d="M3 6h14M3 10h14M3 14h9" />
      <circle cx="14" cy="14" r="2" />
    </>
  ),
  memory: (
    <>
      <rect x="4" y="3" width="12" height="14" rx="2" />
      <path d="M7 7h6M7 10h6M7 13h4" />
    </>
  ),
  // Four-point spark — "capability" — distinct from triggers' bolt shape.
  skills: (
    <>
      <path d="M10 2l1.8 6.2L18 10l-6.2 1.8L10 18l-1.8-6.2L2 10l6.2-1.8z" />
    </>
  ),
  triggers: (
    <>
      <path d="M10 2v6M10 12v6" />
      <path d="M3 7l3 3-3 3M17 7l-3 3 3 3" />
    </>
  ),
  files: (
    <>
      <path d="M4 4h5l2 2h5v9a1 1 0 0 1-1 1H4z" />
    </>
  ),
  settings: (
    <>
      <circle cx="10" cy="10" r="2.5" />
      <path d="M10 3v2M10 15v2M3 10h2M15 10h2M5 5l1.5 1.5M13.5 13.5L15 15M5 15l1.5-1.5M13.5 6.5L15 5" />
    </>
  ),
  docs: (
    <>
      <path d="M4 3h7l3 3v11H4z" />
      <path d="M11 3v3h3" />
      <path d="M6 9h6M6 12h6M6 15h4" />
    </>
  ),
  search: (
    <>
      <circle cx="9" cy="9" r="5" />
      <path d="M13 13l4 4" />
    </>
  ),
  more: (
    <>
      <circle cx="4" cy="10" r="1.2" />
      <circle cx="10" cy="10" r="1.2" />
      <circle cx="16" cy="10" r="1.2" />
    </>
  ),
  close: (
    <>
      <path d="M5 5l10 10M15 5L5 15" />
    </>
  ),
  check: (
    <>
      <path d="M4 10l4 4 8-8" />
    </>
  ),
  sun: (
    <>
      <circle cx="10" cy="10" r="3" />
      <path d="M10 2v2M10 16v2M2 10h2M16 10h2M5 5l1.5 1.5M13.5 13.5L15 15M5 15l1.5-1.5M13.5 6.5L15 5" />
    </>
  ),
  moon: (
    <>
      <path d="M16 12a6 6 0 1 1-8-8 6 6 0 0 0 8 8z" />
    </>
  ),
  plus: (
    <>
      <path d="M10 4v12M4 10h12" />
    </>
  ),
  play: (
    <>
      <path d="M6 4l9 6-9 6z" />
    </>
  ),
  kill: (
    <>
      <rect x="5" y="5" width="10" height="10" rx="1" />
    </>
  ),
  github: (
    <>
      <path d="M10 2a8 8 0 0 0-2.5 15.6c.4.1.5-.2.5-.4v-1.4c-2.2.5-2.7-1-2.7-1-.4-.9-1-1.2-1-1.2-.8-.5.1-.5.1-.5.9.1 1.3.9 1.3.9.8 1.3 2 1 2.5.7.1-.6.3-1 .6-1.2-1.8-.2-3.6-.9-3.6-3.9 0-.9.3-1.6.8-2.1-.1-.2-.4-1 .1-2.1 0 0 .7-.2 2.2.8a7.5 7.5 0 0 1 4 0c1.5-1 2.2-.8 2.2-.8.4 1.1.2 1.9.1 2.1.5.5.8 1.2.8 2.1 0 3-1.8 3.7-3.6 3.9.3.2.5.7.5 1.4v2.1c0 .2.1.5.6.4A8 8 0 0 0 10 2z" />
    </>
  ),
  'chevron-right': (
    <>
      <path d="M8 5l5 5-5 5" />
    </>
  ),
  'chevron-left': (
    <>
      <path d="M12 5l-5 5 5 5" />
    </>
  ),
  'chevron-down': (
    <>
      <path d="M5 8l5 5 5-5" />
    </>
  ),
  'chevron-up': (
    <>
      <path d="M5 12l5-5 5 5" />
    </>
  ),
  // Feed — stacked lines with a leading dot (a curated stream).
  feed: (
    <>
      <path d="M4 6h9M4 10h12M4 14h7" />
      <circle cx="16.5" cy="6" r="1.3" />
    </>
  ),
  fullscreen: (
    <>
      <path d="M3 7V3h4M17 7V3h-4M3 13v4h4M17 13v4h-4" />
    </>
  ),
  'fullscreen-exit': (
    <>
      <path d="M7 3v4H3M13 3v4h4M7 17v-4H3M13 17v-4h4" />
    </>
  ),
  // Diagonal arrows — "make this box bigger/smaller" (the chat composer),
  // kept distinct from `fullscreen`, which the chat header uses for focus mode.
  expand: (
    <>
      <path d="M12 3h5v5M17 3l-6 6M8 17H3v-5M3 17l6-6" />
    </>
  ),
  // Left-right arrows — "use the full width" (chat settings' Full-width chat).
  width: (
    <>
      <path d="M3 10h14M6 7l-3 3 3 3M14 7l3 3-3 3" />
    </>
  ),
  collapse: (
    <>
      <path d="M16 9h-5V4M11 9l6-6M4 11h5v5M9 11l-6 6" />
    </>
  ),
  inbox: (
    <>
      <path d="M3 11h4l1 2h4l1-2h4M3 11l2-6h10l2 6v6H3z" />
    </>
  ),
  chat: (
    <>
      <path d="M4 4h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H8l-4 3z" />
    </>
  ),
  terminal: (
    <>
      <rect x="3" y="4" width="14" height="12" rx="1" />
      <path d="M6 9l2 2-2 2M10 13h4" />
    </>
  ),
  // Chip/CPU glyph with pins — the "workspace hypervisor" mark.
  hypervisor: (
    <>
      <rect x="5" y="5" width="10" height="10" rx="2" />
      <rect x="8" y="8" width="4" height="4" rx="1" />
      <path d="M8 2v3M12 2v3M8 15v3M12 15v3M2 8h3M2 12h3M15 8h3M15 12h3" />
    </>
  ),
  link: (
    <>
      <path d="M9 11l-2 2a3 3 0 0 1-4-4l2-2M11 9l2-2a3 3 0 0 1 4 4l-2 2M7 13l6-6" />
    </>
  ),
  // Handheld radio — antenna + body + PTT grille — the Walkie-Talkie mark.
  walkie: (
    <>
      <path d="M13 3l3 3" />
      <rect x="5" y="6" width="8" height="12" rx="1.5" />
      <path d="M7 9h4M9 12v4" />
    </>
  ),
  unlink: (
    <>
      <path d="M8 12l-1 1a3 3 0 0 1-4-4l2-2M12 8l1-1a3 3 0 0 1 4 4l-1 1M14 3v2M17 6h-2M3 17l2-2" />
    </>
  ),
  // Microphone — capsule + stand — the voice-input (push-to-talk) mark.
  mic: (
    <>
      <rect x="7.5" y="2.5" width="5" height="9" rx="2.5" />
      <path d="M4.5 9.5a5.5 5.5 0 0 0 11 0M10 15v2.5" />
    </>
  ),
  // Loudspeaker + sound wave — the speak-replies (TTS) mark.
  speaker: (
    <>
      <path d="M11 4L6.8 7.5H4a1 1 0 0 0-1 1v3a1 1 0 0 0 1 1h2.8L11 16V4z" />
      <path d="M13.5 8a3.2 3.2 0 0 1 0 4M15.5 6a6 6 0 0 1 0 8" />
    </>
  ),
  download: (
    <>
      <path d="M10 3v9M6 9l4 4 4-4M4 16h12" />
    </>
  ),
  copy: (
    <>
      <rect x="7.5" y="7.5" width="9" height="9" rx="1.6" />
      <path d="M4.5 12.5h-1A1.5 1.5 0 0 1 2 11V4.5A1.5 1.5 0 0 1 3.5 3H10a1.5 1.5 0 0 1 1.5 1.5v1" />
    </>
  ),
  upload: (
    <>
      <path d="M10 13V4M6 8l4-4 4 4M4 16h12" />
    </>
  ),
  'arrow-up': (
    <>
      <path d="M10 16V4M5 9l5-5 5 5" />
    </>
  ),
  desktop: (
    <>
      <rect x="3" y="4" width="14" height="9" rx="1" />
      <path d="M7 17h6M10 13v4" />
    </>
  ),
  apps: (
    <>
      <rect x="3" y="3" width="6" height="6" rx="1" />
      <rect x="11" y="3" width="6" height="6" rx="1" />
      <rect x="3" y="11" width="6" height="6" rx="1" />
      <rect x="11" y="11" width="6" height="6" rx="1" />
    </>
  ),
  image: (
    <>
      <rect x="3" y="4" width="14" height="12" rx="1.5" />
      <circle cx="7.5" cy="8.5" r="1.5" />
      <path d="M4 15l4-4 3 3 3-3 3 3" />
    </>
  ),
  trash: (
    <>
      <path d="M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10" />
    </>
  ),
  pencil: (
    <>
      <path d="M4 16l1-3 8-8 2 2-8 8-3 1z" />
    </>
  ),
  // Kanban board — one outline split into four quadrants — the Mission
  // Control mark. Distinct from apps' four separate rounded squares.
  mission: (
    <>
      <rect x="3" y="3" width="14" height="14" rx="1.5" />
      <path d="M10 3v14M3 10h7M10 8h7" />
    </>
  ),
  // AI CTO — a compass rose: strategic direction / "which way to head next".
  cto: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M13 7l-1.8 4.2L7 13l1.8-4.2L13 7z" />
    </>
  ),
  // Kanban columns — an external board someone else is tracking.
  board: (
    <>
      <rect x="2.5" y="3.5" width="15" height="13" rx="1.5" />
      <path d="M7.5 3.5v13M12.5 3.5v13" />
    </>
  ),
  // A branch joining another — a pull request.
  pulls: (
    <>
      <circle cx="5.5" cy="5" r="2" />
      <circle cx="5.5" cy="15" r="2" />
      <circle cx="14.5" cy="15" r="2" />
      <path d="M5.5 7v6M14.5 13V8.5A2.5 2.5 0 0 0 12 6h-2M11.5 4l-2 2 2 2" />
    </>
  ),
  // A half dial with its needle - how much of a limit is used.
  usage: (
    <>
      <path d="M3 14a7 7 0 0 1 14 0" />
      <path d="M10 14l3.5-4.5" />
      <circle cx="10" cy="14" r="1.2" />
      <path d="M3 17h14" />
    </>
  ),
  // Window with a sidebar — the rail's Workspace disclosure: "the rest of the
  // app", distinct from desktop's monitor and apps' four squares.
  workspace: (
    <>
      <rect x="3" y="4" width="14" height="12" rx="1.5" />
      <path d="M8 4v12M10.5 8h4M10.5 11h4" />
    </>
  ),
  // Circled "i" — a lightweight help/info affordance.
  info: (
    <>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 13.5V9" />
      <path d="M10 6.6h0.01" />
    </>
  ),
};

const PATHS: Record<IconName, JSX.Element> = {
  ...BASE,
  security: BASE.inbox,
  'sidebar-collapse': BASE['chevron-left'],
  'sidebar-expand': BASE['chevron-right'],
  'disclosure-open': BASE['chevron-down'],
  'disclosure-closed': BASE['chevron-right'],
};

/** Pixel icons only come at whole multiples of their grid: 16px, or 32px
 *  where a caller asks for a large icon. A fractional scale blurs the pixels. */
export function retroIconSize(size: number): 16 | 32 {
  return size >= 24 ? 32 : 16;
}

export function Icon({ name, size = 16, stroke = 1.6, class: klass }: { name: IconName; size?: number; stroke?: number; class?: string }) {
  const runs = skin.value === 'retro' ? retroIconRuns(name) : null;
  if (runs) {
    const px = retroIconSize(size);
    return (
      <svg
        width={px}
        height={px}
        viewBox="0 0 16 16"
        shape-rendering="crispEdges"
        class={klass ? `icon-retro ${klass}` : 'icon-retro'}
        data-icon={name}
        aria-hidden="true"
      >
        {runs.map((r) => (
          <path key={r.fill} fill={r.fill} d={r.d} />
        ))}
      </svg>
    );
  }
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      stroke-width={stroke}
      stroke-linecap="round"
      stroke-linejoin="round"
      class={klass}
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  );
}
