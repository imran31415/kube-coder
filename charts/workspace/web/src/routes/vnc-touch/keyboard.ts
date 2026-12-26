/**
 * Which modifiers to send along with a typed character (#1113 review).
 *
 * A printable `KeyboardEvent.key` already has every modifier that composed it
 * folded in. AltGr arrives as Ctrl+Alt on Windows (German AltGr+Q is
 * `key: '@'` with ctrlKey and altKey), and macOS Option composes characters
 * (Option+L is `key: '@'` with altKey). Forwarding those flags would send
 * Ctrl+Alt+@ or Alt+@ to the remote. So a composed character goes alone.
 *
 * A key counts as composed when:
 *  - the browser reports AltGraph, or the character is non-ASCII (€, ƒ, é); or
 *  - it is ASCII punctuation that the key does not produce on a US layout,
 *    unshifted or (with Shift held) shifted, AND Alt is held. Alt is the
 *    modifier that composes (macOS Option, Windows AltGr = Ctrl+Alt); Ctrl
 *    alone composes nothing on any common layout, so Ctrl-only chords stay
 *    shortcuts: Ctrl++ / Ctrl+Shift+` / Ctrl+Shift+1, and AZERTY Ctrl+1 (&).
 *
 * Known trade-off: on a non-US layout an Alt-only chord whose character is
 * not on that US key (AZERTY Alt+1 = &) is read as an Option composition and
 * typed without Alt.
 */
import type { Modifier } from './modifiers';

export interface KeyChord {
  key: string;
  code: string;
  ctrlKey: boolean;
  altKey: boolean;
  metaKey: boolean;
  shiftKey?: boolean;
  /** `getModifierState('AltGraph')`, where the browser reports it. */
  altGraph: boolean;
}

/** US-layout punctuation per key code: [unshifted, shifted]. */
const US_PUNCTUATION: Record<string, readonly [string, string]> = {
  Backquote: ['`', '~'], Minus: ['-', '_'], Equal: ['=', '+'],
  BracketLeft: ['[', '{'], BracketRight: [']', '}'], Backslash: ['\\', '|'],
  Semicolon: [';', ':'], Quote: ["'", '"'], Comma: [',', '<'], Period: ['.', '>'],
  Slash: ['/', '?'], Space: [' ', ' '],
  Digit1: ['1', '!'], Digit2: ['2', '@'], Digit3: ['3', '#'], Digit4: ['4', '$'], Digit5: ['5', '%'],
  Digit6: ['6', '^'], Digit7: ['7', '&'], Digit8: ['8', '*'], Digit9: ['9', '('], Digit0: ['0', ')'],
};

/** True when the US layout gives `key` on this physical key (Shift as held). */
function isUsCharForKey(key: string, code: string, shift: boolean): boolean {
  const pair = US_PUNCTUATION[code];
  if (!pair) return false;
  return key === pair[0] || (shift && key === pair[1]);
}

/** True when Ctrl/Alt took part in producing `key`. */
function isComposed(e: KeyChord): boolean {
  if (e.altGraph) return true;
  if (e.key.length !== 1 || e.key.charCodeAt(0) > 0x7e) return true;
  // ASCII letters and digits: a shortcut on any Latin layout (AZERTY's
  // Ctrl+A is code KeyQ, so the code itself can't be compared).
  if (/^[a-z0-9]$/i.test(e.key)) return false;
  if (isUsCharForKey(e.key, e.code, !!e.shiftKey)) return false;
  return e.altKey;
}

export function printableKeyModifiers(e: KeyChord): Modifier[] {
  const composed = (e.ctrlKey || e.altKey || e.altGraph) && isComposed(e);
  const mods: Modifier[] = [];
  if (!composed && e.ctrlKey) mods.push('ctrl');
  if (!composed && e.altKey) mods.push('alt');
  if (e.metaKey) mods.push('super');
  return mods;
}

/** Physical modifiers held during a pointer or key event. */
export function heldModifiers(e: { shiftKey: boolean; ctrlKey: boolean; altKey: boolean; metaKey: boolean }): Modifier[] {
  const m: Modifier[] = [];
  if (e.ctrlKey) m.push('ctrl');
  if (e.altKey) m.push('alt');
  if (e.metaKey) m.push('super');
  if (e.shiftKey) m.push('shift');
  return m;
}
