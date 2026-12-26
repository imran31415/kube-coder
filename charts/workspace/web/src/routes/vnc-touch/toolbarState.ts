/**
 * What the touch viewer remembers between visits (#1113): whether the
 * floating bar is collapsed and which input mode was in use.
 */
import type { GestureMode } from './gestures';

export interface ToolbarState {
  collapsed: boolean;
  mode: GestureMode;
}

export const TOOLBAR_STATE_KEY = 'kc.vncTouch.toolbar';

export const DEFAULT_TOOLBAR_STATE: ToolbarState = { collapsed: false, mode: 'trackpad' };

function storage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    // Safari private mode and sandboxed iframes can throw on access.
    return null;
  }
}

export function loadToolbarState(): ToolbarState {
  const raw = storage()?.getItem(TOOLBAR_STATE_KEY);
  if (!raw) return { ...DEFAULT_TOOLBAR_STATE };
  try {
    const v = JSON.parse(raw) as Partial<ToolbarState>;
    return {
      collapsed: typeof v.collapsed === 'boolean' ? v.collapsed : DEFAULT_TOOLBAR_STATE.collapsed,
      mode: v.mode === 'direct' || v.mode === 'trackpad' ? v.mode : DEFAULT_TOOLBAR_STATE.mode,
    };
  } catch {
    return { ...DEFAULT_TOOLBAR_STATE };
  }
}

export function saveToolbarState(state: ToolbarState): void {
  try {
    storage()?.setItem(TOOLBAR_STATE_KEY, JSON.stringify(state));
  } catch {
    // Quota or a disabled store: the bar still works, it just won't remember.
  }
}
