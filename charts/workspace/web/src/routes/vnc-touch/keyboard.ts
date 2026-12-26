/**
 * Which modifiers to send along with a typed character (#1113 review).
 *
 * A printable `KeyboardEvent.key` already has every modifier that composed it
 * folded in. AltGr arrives as Ctrl+Alt on Windows and Linux (German AltGr+Q is
 * `key: '@'` with ctrlKey and altKey), and macOS Option composes characters
 * (Option+L is `key: '@'` with altKey). Forwarding those flags would send
 * Ctrl+Alt+@ or Alt+@ to the remote. So a composed character goes alone, and
 * Ctrl/Alt are kept only when the key reads as the unmodified key would:
 * real shortcuts such as Ctrl+C, Alt+F, Ctrl+/ and Alt+. still work.
 */
import type { Modifier } from './modifiers';

export interface KeyChord {
  key: string;
  code: string;
  ctrlKey: boolean;
  altKey: boolean;
  metaKey: boolean;
  /** `getModifierState('AltGraph')`, where the browser reports it. */
  altGraph: boolean;
}

/** What an unshifted US-layout key produces, for the punctuation keys. */
const PUNCTUATION_BY_CODE: Record<string, string> = {
  Minus: '-', Equal: '=', BracketLeft: '[', BracketRight: ']', Backslash: '\\',
  Semicolon: ';', Quote: "'", Backquote: '`', Comma: ',', Period: '.', Slash: '/', Space: ' ',
};

/** True when Ctrl/Alt plausibly did not take part in producing `key`. */
function isUncomposed(key: string, code: string): boolean {
  // ASCII letters and digits: a real shortcut on any Latin layout (AZERTY's
  // Ctrl+A is code KeyQ, so the code itself can't be compared).
  if (/^[a-z0-9]$/i.test(key)) return true;
  // Non-ASCII from Ctrl/Alt held: composed (AltGr+E = €, Option+F = ƒ).
  if (key.length !== 1 || key.charCodeAt(0) > 0x7e) return false;
  // ASCII punctuation: uncomposed only if it is what that key gives alone.
  return PUNCTUATION_BY_CODE[code] === key;
}

export function printableKeyModifiers(e: KeyChord): Modifier[] {
  const composed = e.altGraph || ((e.ctrlKey || e.altKey) && !isUncomposed(e.key, e.code));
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
