import { describe, expect, it } from 'vitest';
import { printableKeyModifiers, type KeyChord } from './keyboard';

const k = (over: Partial<KeyChord>): KeyChord => ({
  key: 'a', code: 'KeyA', ctrlKey: false, altKey: false, metaKey: false, altGraph: false, ...over,
});

describe('printableKeyModifiers — which modifiers to send with a typed character', () => {
  it('AltGr-composed characters go alone (German AltGr+Q = @, reported with ctrl+alt)', () => {
    expect(printableKeyModifiers(k({ key: '@', code: 'KeyQ', ctrlKey: true, altKey: true, altGraph: true }))).toEqual([]);
  });

  it('…even where the browser does not report AltGraph (AltGr+7 = {, AltGr+E = €)', () => {
    expect(printableKeyModifiers(k({ key: '{', code: 'Digit7', ctrlKey: true, altKey: true }))).toEqual([]);
    expect(printableKeyModifiers(k({ key: '€', code: 'KeyE', ctrlKey: true, altKey: true }))).toEqual([]);
  });

  it('Mac Option compositions go alone (Option+L = @, Option+F = ƒ)', () => {
    expect(printableKeyModifiers(k({ key: '@', code: 'KeyL', altKey: true }))).toEqual([]);
    expect(printableKeyModifiers(k({ key: 'ƒ', code: 'KeyF', altKey: true }))).toEqual([]);
  });

  it('keeps real Ctrl/Alt/Cmd shortcuts', () => {
    expect(printableKeyModifiers(k({ key: 'c', code: 'KeyC', ctrlKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: 'f', code: 'KeyF', altKey: true }))).toEqual(['alt']);
    expect(printableKeyModifiers(k({ key: 'c', code: 'KeyC', metaKey: true }))).toEqual(['super']);
    expect(printableKeyModifiers(k({ key: 't', code: 'KeyT', ctrlKey: true, altKey: true }))).toEqual(['ctrl', 'alt']);
  });

  it('keeps Ctrl+letter on non-QWERTY layouts (AZERTY Ctrl+A is code KeyQ)', () => {
    expect(printableKeyModifiers(k({ key: 'a', code: 'KeyQ', ctrlKey: true }))).toEqual(['ctrl']);
  });

  it('keeps Ctrl/Alt with unshifted punctuation (Ctrl+/, Alt+.)', () => {
    expect(printableKeyModifiers(k({ key: '/', code: 'Slash', ctrlKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: '.', code: 'Period', altKey: true }))).toEqual(['alt']);
  });

  it('plain typing has no modifiers', () => {
    expect(printableKeyModifiers(k({ key: 'é', code: 'Digit2' }))).toEqual([]);
  });
});

describe('printableKeyModifiers — round 2 (#1133): shortcuts that need Shift or a non-US layout', () => {
  it('keeps Ctrl on Shift+punctuation shortcuts (Ctrl++ zoom, Ctrl+Shift+`, Ctrl+Shift+1)', () => {
    expect(printableKeyModifiers(k({ key: '+', code: 'Equal', ctrlKey: true, shiftKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: '~', code: 'Backquote', ctrlKey: true, shiftKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: '!', code: 'Digit1', ctrlKey: true, shiftKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: '!', code: 'Digit1', altKey: true, shiftKey: true }))).toEqual(['alt']);
  });

  it('keeps Ctrl on a non-US layout, where Ctrl alone never composes (AZERTY Ctrl+1 = &)', () => {
    expect(printableKeyModifiers(k({ key: '&', code: 'Digit1', ctrlKey: true }))).toEqual(['ctrl']);
    expect(printableKeyModifiers(k({ key: '-', code: 'Digit6', ctrlKey: true }))).toEqual(['ctrl']);
  });

  it('a shifted character without Shift held is still composed (Windows AltGr+7 = { has no Shift)', () => {
    expect(printableKeyModifiers(k({ key: '{', code: 'Digit7', ctrlKey: true, altKey: true }))).toEqual([]);
    expect(printableKeyModifiers(k({ key: '{', code: 'BracketLeft', ctrlKey: true, altKey: true }))).toEqual([]);
  });
});
