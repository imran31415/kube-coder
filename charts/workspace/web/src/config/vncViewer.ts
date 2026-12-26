/**
 * Which VNC viewer to open (#1113): the dashboard's touch viewer or stock
 * noVNC (`/vnc-direct/vnc.html`).
 *
 * Default ("auto"): touch viewer when the primary pointer is coarse (phones,
 * tablets, the mobile app's WebView), stock noVNC otherwise — so a desktop
 * browser keeps exactly the viewer it had. Either can be forced, and the
 * choice is remembered per browser.
 */

export type VncViewerPref = 'auto' | 'touch' | 'classic';
export type VncKind = 'touch' | 'classic';

export const VNC_VIEWER_PREF_KEY = 'kc.vncViewer';

/** App-level route of the touch viewer (rendered outside the app shell). */
export const VNC_TOUCH_PATH = '/vnc-touch';

export function getVncViewerPref(): VncViewerPref {
  try {
    const v = window.localStorage.getItem(VNC_VIEWER_PREF_KEY);
    return v === 'touch' || v === 'classic' ? v : 'auto';
  } catch {
    return 'auto';
  }
}

export function setVncViewerPref(pref: VncViewerPref): void {
  try {
    if (pref === 'auto') window.localStorage.removeItem(VNC_VIEWER_PREF_KEY);
    else window.localStorage.setItem(VNC_VIEWER_PREF_KEY, pref);
  } catch {
    // Storage unavailable: the choice lasts for this page only.
  }
}

export function isCoarsePointer(): boolean {
  try {
    return typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(pointer: coarse)').matches;
  } catch {
    return false;
  }
}

/** True when VNC should open in the touch viewer. */
export function prefersTouchVnc(pref: VncViewerPref = getVncViewerPref()): boolean {
  if (pref === 'touch') return true;
  if (pref === 'classic') return false;
  return isCoarsePointer();
}

/** Which viewer a loaded page path is, or null (about:blank, unknown). */
export function vncKindFromPath(pathname: string): VncKind | null {
  if (pathname.endsWith(VNC_TOUCH_PATH) || pathname.endsWith(`${VNC_TOUCH_PATH}/`)) return 'touch';
  if (pathname.includes('/vnc-direct/')) return 'classic';
  return null;
}
