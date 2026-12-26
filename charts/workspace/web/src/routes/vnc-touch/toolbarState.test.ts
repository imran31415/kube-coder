import { beforeEach, describe, expect, it } from 'vitest';
import { DEFAULT_TOOLBAR_STATE, loadToolbarState, saveToolbarState, TOOLBAR_STATE_KEY } from './toolbarState';

beforeEach(() => localStorage.clear());

describe('touch bar state persistence', () => {
  it('defaults to an expanded bar in trackpad mode', () => {
    expect(loadToolbarState()).toEqual({ collapsed: false, mode: 'trackpad' });
    expect(DEFAULT_TOOLBAR_STATE.collapsed).toBe(false);
  });

  it('round-trips collapsed state and mode', () => {
    saveToolbarState({ collapsed: true, mode: 'direct' });
    expect(JSON.parse(localStorage.getItem(TOOLBAR_STATE_KEY) ?? '{}')).toEqual({ collapsed: true, mode: 'direct' });
    expect(loadToolbarState()).toEqual({ collapsed: true, mode: 'direct' });
  });

  it('ignores corrupt or foreign values field by field', () => {
    localStorage.setItem(TOOLBAR_STATE_KEY, '{not json');
    expect(loadToolbarState()).toEqual(DEFAULT_TOOLBAR_STATE);
    localStorage.setItem(TOOLBAR_STATE_KEY, JSON.stringify({ collapsed: 'yes', mode: 'pinch' }));
    expect(loadToolbarState()).toEqual(DEFAULT_TOOLBAR_STATE);
    localStorage.setItem(TOOLBAR_STATE_KEY, JSON.stringify({ collapsed: true }));
    expect(loadToolbarState()).toEqual({ collapsed: true, mode: 'trackpad' });
  });
});
