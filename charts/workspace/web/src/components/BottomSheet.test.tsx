import { act, render, screen } from '@testing-library/preact';
import { afterEach, describe, expect, it } from 'vitest';
import { BottomSheet, sheetStyle } from './BottomSheet';

/** A visualViewport stub whose listeners fire on demand. */
function stubVisualViewport(height: number, offsetTop = 0) {
  const listeners: Record<string, Array<() => void>> = { resize: [], scroll: [] };
  const vv = {
    height,
    offsetTop,
    addEventListener: (t: string, cb: () => void) => listeners[t]?.push(cb),
    removeEventListener: (t: string, cb: () => void) => {
      listeners[t] = (listeners[t] ?? []).filter((f) => f !== cb);
    },
  };
  Object.defineProperty(window, 'visualViewport', { value: vv, configurable: true, writable: true });
  return {
    fire(next: Partial<{ height: number; offsetTop: number }>) {
      Object.assign(vv, next);
      [...listeners.resize, ...listeners.scroll].forEach((f) => f());
    },
  };
}

const realVV = Object.getOwnPropertyDescriptor(window, 'visualViewport');
const realInner = window.innerHeight;

afterEach(() => {
  if (realVV) Object.defineProperty(window, 'visualViewport', realVV);
  else delete (window as { visualViewport?: unknown }).visualViewport;
  Object.defineProperty(window, 'innerHeight', { value: realInner, configurable: true, writable: true });
});

describe('sheetStyle', () => {
  it('falls back to vh without a visual viewport', () => {
    expect(sheetStyle('peek', null)).toEqual({ height: '50vh' });
    expect(sheetStyle('full', null)).toEqual({ height: '92vh' });
  });

  it('sizes from the visible height and sits on top of the keyboard', () => {
    // 844 tall phone with a 336px keyboard: 508 visible.
    expect(sheetStyle('peek', { height: 508, bottom: 336 })).toEqual({
      height: '254px',
      maxHeight: '467px',
      bottom: '336px',
    });
  });
});

describe('BottomSheet keyboard sizing', () => {
  it('shrinks above the keyboard when the visual viewport does', () => {
    Object.defineProperty(window, 'innerHeight', { value: 844, configurable: true, writable: true });
    const vp = stubVisualViewport(844);
    render(
      <BottomSheet open onClose={() => {}} title="Chat settings">
        <p>body</p>
      </BottomSheet>,
    );
    const sheet = screen.getByRole('dialog', { name: 'Chat settings' }) as HTMLElement;
    expect(sheet.style.height).toBe('422px');
    expect(sheet.style.bottom).toBe('0px');

    act(() => vp.fire({ height: 508 })); // iOS keyboard: layout height unchanged
    expect(sheet.style.height).toBe('254px');
    expect(sheet.style.bottom).toBe('336px');
  });
});
