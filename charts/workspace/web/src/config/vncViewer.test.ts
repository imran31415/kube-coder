import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { classicVncUrl, touchVncUrl, vncUrl } from '../api/tasks';
import { getVncViewerPref, prefersTouchVnc, setVncViewerPref, vncKindFromPath, VNC_VIEWER_PREF_KEY } from './vncViewer';

function stubPointer(coarse: boolean) {
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: q === '(pointer: coarse)' ? coarse : false,
    media: q,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
}

beforeEach(() => {
  localStorage.clear();
  (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__ = '/oauth';
});
afterEach(() => {
  vi.unstubAllGlobals();
  delete (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__;
});

describe('VNC viewer choice (#1113)', () => {
  it('desktop (fine pointer) keeps stock noVNC by default', () => {
    stubPointer(false);
    expect(prefersTouchVnc()).toBe(false);
    expect(vncUrl()).toMatch(/^\/oauth\/vnc-direct\/vnc\.html\?/);
  });

  it('a touch device (coarse pointer) gets the touch viewer by default', () => {
    stubPointer(true);
    expect(prefersTouchVnc()).toBe(true);
    expect(vncUrl()).toMatch(/\/vnc-touch\?t=\d+$/);
    expect(vncUrl()).not.toContain('vnc-direct');
  });

  it('an explicit choice wins over the pointer type and is remembered', () => {
    stubPointer(true);
    setVncViewerPref('classic');
    expect(localStorage.getItem(VNC_VIEWER_PREF_KEY)).toBe('classic');
    expect(vncUrl()).toContain('/vnc-direct/vnc.html');
    stubPointer(false);
    setVncViewerPref('touch');
    expect(getVncViewerPref()).toBe('touch');
    expect(vncUrl()).toContain('/vnc-touch');
    setVncViewerPref('auto');
    expect(localStorage.getItem(VNC_VIEWER_PREF_KEY)).toBeNull();
    expect(prefersTouchVnc()).toBe(false);
  });

  it('ignores unknown stored values', () => {
    localStorage.setItem(VNC_VIEWER_PREF_KEY, 'kasm');
    expect(getVncViewerPref()).toBe('auto');
  });

  it('the classic URL is exactly what the dashboard opened before', () => {
    const q = new URLSearchParams(classicVncUrl().split('?')[1]);
    expect(q.get('path')).toBe('oauth/websockify');
    expect(q.get('autoconnect')).toBe('true');
    expect(q.get('resize')).toBe('scale');
  });

  it('the touch URL is an SPA route under the page prefix', () => {
    expect(touchVncUrl()).toMatch(/^\/vnc-touch\?t=\d+$/);
  });
});

describe('vncKindFromPath', () => {
  it('tells the two viewers apart under any prefix and ignores other pages', () => {
    expect(vncKindFromPath('/vnc-touch')).toBe('touch');
    expect(vncKindFromPath('/oauth/vnc-touch')).toBe('touch');
    expect(vncKindFromPath('/next/vnc-touch')).toBe('touch');
    expect(vncKindFromPath('/oauth/vnc-direct/vnc.html')).toBe('classic');
    expect(vncKindFromPath('blank')).toBeNull();
    expect(vncKindFromPath('')).toBeNull();
  });
});
