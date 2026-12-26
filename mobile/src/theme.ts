/**
 * Design tokens for the kube-coder mobile app.
 *
 * Mirrors the dashboard SPA's "Slate" system (charts/workspace/web/src/
 * styles/tokens.css, dark mode): a dark slate palette whose surfaces step
 * visibly apart, a single emerald accent, 1px hairline borders, 4–8px radii and
 * soft glows on live status. The desktop app renders this same UI, so these
 * values reach it too. Keep them in step with tokens.css.
 *
 * The values below are the default skin. applySkin('retro') overwrites them in
 * place, once, before any screen module loads (src/Boot.tsx), so call sites
 * just read `colors.x` and never ask which skin is on.
 */
import { Platform, type TextStyle, type ViewStyle } from 'react-native';

import { retroChrome, retroColors, retroGradients } from './retro';
import type { Skin } from './skin';

const slateColors = {
  bg: '#12171f', // page background (slate, not pure black, so surfaces sit above it)
  bgElevated: '#1a202b', // surface — cards/panels/headers
  card: '#1a202b', // surface
  cardHover: '#222935', // surface-2 — inputs, hover fill, elevated
  surface2: '#222935', // input bg / hover
  surface3: '#2c3442', // highest surface / track
  border: '#323b4a', // hairline border / divider
  borderStrong: '#454f61', // stronger border (hover, emphasis)
  text: '#e8ebf1', // primary text
  textMuted: '#b4bccb', // secondary
  textFaint: '#97a0b1', // tertiary / placeholder / captions (≥4.5:1 on surface3)
  // Emerald accent: primary actions are emerald fills with near-black text.
  accent: '#10b981',
  accentAlt: '#34d399', // accent-strong (hover / CTA border)
  accentSoft: 'rgba(16,185,129,0.12)', // selection / active-row wash
  accentText: '#03140d', // on-accent — text/icon sitting on an accent fill
  // Semantic colours: used as text + border tints, rarely as fills.
  success: '#10b981',
  warning: '#f59e0b',
  danger: '#f87171',
  info: '#60a5fa',
  // Soft wash + hairline for the semantic hues above, so a tinted card or
  // badge never spells an rgba() literal at the call site — the same role
  // accentSoft plays for the achromatic accent. Keep the channels in step
  // with the hexes above if those ever change.
  dangerSoft: 'rgba(248,113,113,0.06)', // danger wash (#f87171)
  dangerBorder: 'rgba(248,113,113,0.35)',
  infoSoft: 'rgba(96,165,250,0.10)', // info wash (#60a5fa)
  infoBorder: 'rgba(96,165,250,0.45)',
  successBorder: 'rgba(16,185,129,0.45)', // success hairline (#10b981)
  // task status colours (the one place chromatic hues appear, as tints)
  running: '#60a5fa',
  waiting: '#f59e0b',
  done: '#10b981',
  error: '#f87171',
  killed: '#97a0b1',
  // Terminal output. ANSI colours are tuned for a dark well, so Retro keeps
  // one instead of following bg/text.
  termBg: '#12171f',
  termText: '#e8ebf1',
};

export type ThemeColors = Record<keyof typeof slateColors, string>;
export const colors: ThemeColors = slateColors;

/**
 * Gradients (consumed by expo-linear-gradient). The theme has no gradient
 * fills, so `primary`/`brand` are flattened to the solid emerald accent — every
 * existing <LinearGradient> CTA/brand mark renders as a flat accent panel with
 * no call-site changes. `header` is a barely-there surface step.
 */
export type Gradient = readonly [string, string];
export type ThemeGradients = Record<'primary' | 'header' | 'brand', Gradient>;
export const gradients: ThemeGradients = {
  primary: ['#10b981', '#10b981'],
  header: ['#1a202b', '#12171f'],
  brand: ['#10b981', '#10b981'],
};

/**
 * Style fragments only a skin fills in. Empty in the default skin, so
 * spreading one into a style changes nothing there.
 */
export interface ThemeChrome {
  raised: ViewStyle; // cards, buttons, sheets: beveled out
  well: ViewStyle; // text fields: beveled in, white
  pressed: ViewStyle; // a held button, the selected row or tab
  primary: ViewStyle; // the primary action's own bevel
  titleBar: ViewStyle; // screen headers and the drawer's brand row
  titleText: TextStyle;
  titleSubtext: TextStyle;
  onTitleBar: ViewStyle; // a borderless control or label placed on a title bar
}
export const chrome: ThemeChrome = {
  raised: {},
  well: {},
  pressed: {},
  primary: {},
  titleBar: {},
  titleText: {},
  titleSubtext: {},
  onTitleBar: {},
};

export const space = {
  xs: 4,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 24,
  xxl: 32,
} as const;

export const radius = {
  sm: 4, // inputs, chips, small buttons, segments
  md: 6, // buttons, cards, rows, toasts
  lg: 8, // big panels, sections, empty-state icon
  xl: 10, // modals / bottom sheets (the one softer corner)
  pill: 999,
};

export const font = {
  size: {
    xs: 11,
    sm: 13,
    md: 15,
    lg: 18,
    xl: 20,
    xxl: 24,
  },
  // No custom sans bundled yet — the system sans (SF / Roboto) is a close
  // neutral stand-in for Geist. Mono is used decoratively (titles, counts,
  // paths); Menlo reads far better than bare 'monospace' on iOS.
  mono: Platform.select({ ios: 'Menlo', default: 'monospace' }) as string,
} as const;

export const shadow: { card: ViewStyle; glow: (color: string) => ViewStyle; float: ViewStyle } = {
  // Cards lean on hairline borders, not shadows — this is intentionally faint,
  // reserved for the few elements that genuinely float above the page.
  card: {
    shadowColor: '#000',
    shadowOpacity: 0.3,
    shadowRadius: 2,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
  // Glowing status dot (web --glow-*): pass the status colour as shadowColor.
  // iOS renders the halo; Android ignores coloured shadows, which is fine.
  glow: (color: string) => ({
    shadowColor: color,
    shadowOpacity: 0.65,
    shadowRadius: 4,
    shadowOffset: { width: 0, height: 0 },
  }),
  // Floating chrome: bottom sheets, modals, toasts (web --shadow-2).
  float: {
    shadowColor: '#000',
    shadowOpacity: 0.45,
    shadowRadius: 16,
    shadowOffset: { width: 0, height: 8 },
    elevation: 12,
  },
};

let skin: Skin = 'default';

/** The skin this run of the app was started with. */
export function currentSkin(): Skin {
  return skin;
}

/** A one-off corner radius (a round button) that Retro squares off. Dots and
 *  the walkie orb stay round in both skins, so they use plain numbers. */
export function round(n: number): number {
  return skin === 'retro' ? 0 : n;
}

/**
 * Put a skin's values into the tokens above. Call once, before any module that
 * builds a StyleSheet from them loads; going back to the default takes a
 * reload.
 */
export function applySkin(next: Skin): void {
  skin = next;
  if (next !== 'retro') return;
  Object.assign(colors, retroColors);
  Object.assign(gradients, retroGradients);
  Object.assign(chrome, retroChrome);
  Object.assign(radius, { sm: 0, md: 0, lg: 0, xl: 0, pill: 0 });
  // Bevels stand in for drop shadows, and status dots do not glow.
  Object.assign(shadow, { card: {}, float: {}, glow: () => ({}) });
}

/** Statuses that want attention or are in flight — their dots glow (web --glow-*). */
export function isLiveStatus(status: string): boolean {
  return ['running', 'waiting', 'waiting_input', 'error'].includes(status);
}

export function statusColor(status: string): string {
  switch (status) {
    case 'running':
      return colors.running;
    case 'waiting':
    case 'waiting_input':
    // Stopped by a restart (#957): not a failure, it can be continued.
    case 'terminated':
      return colors.waiting;
    case 'done':
    case 'completed':
      return colors.done;
    case 'error':
      return colors.error;
    case 'killed':
      return colors.killed;
    default:
      return colors.textMuted;
  }
}
