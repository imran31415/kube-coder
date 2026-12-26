/**
 * X11 keysyms for the keys the touch viewer sends (#1113).
 *
 * Values are from X11's keysymdef.h. noVNC ships the full table, but its npm
 * package only exports `core/rfb.js`, and the touch bar needs only these.
 */

export const XK = {
  BackSpace: 0xff08,
  Tab: 0xff09,
  Return: 0xff0d,
  Escape: 0xff1b,
  Home: 0xff50,
  Left: 0xff51,
  Up: 0xff52,
  Right: 0xff53,
  Down: 0xff54,
  Page_Up: 0xff55,
  Page_Down: 0xff56,
  End: 0xff57,
  Insert: 0xff63,
  Delete: 0xffff,
  Shift_L: 0xffe1,
  Control_L: 0xffe3,
  Alt_L: 0xffe9,
  Super_L: 0xffeb,
  F1: 0xffbe,
} as const;

/** A key to send: its keysym and the DOM `code` noVNC passes along with it. */
export interface KeySpec {
  keysym: number;
  code: string;
}

/** `KeyboardEvent.key` values the viewer maps itself rather than as text. */
const NAMED: Record<string, KeySpec> = {
  Backspace: { keysym: XK.BackSpace, code: 'Backspace' },
  Tab: { keysym: XK.Tab, code: 'Tab' },
  Enter: { keysym: XK.Return, code: 'Enter' },
  Escape: { keysym: XK.Escape, code: 'Escape' },
  Home: { keysym: XK.Home, code: 'Home' },
  End: { keysym: XK.End, code: 'End' },
  PageUp: { keysym: XK.Page_Up, code: 'PageUp' },
  PageDown: { keysym: XK.Page_Down, code: 'PageDown' },
  ArrowLeft: { keysym: XK.Left, code: 'ArrowLeft' },
  ArrowUp: { keysym: XK.Up, code: 'ArrowUp' },
  ArrowRight: { keysym: XK.Right, code: 'ArrowRight' },
  ArrowDown: { keysym: XK.Down, code: 'ArrowDown' },
  Insert: { keysym: XK.Insert, code: 'Insert' },
  Delete: { keysym: XK.Delete, code: 'Delete' },
};
for (let i = 1; i <= 12; i++) {
  NAMED[`F${i}`] = { keysym: XK.F1 + i - 1, code: `F${i}` };
}

export function namedKey(key: string): KeySpec | null {
  return NAMED[key] ?? null;
}

/**
 * Keysym for one typed character. Latin-1 keysyms equal their code point;
 * every other Unicode character is 0x01000000 + code point (the X11 Unicode
 * keysym convention, which x11vnc maps onto the keyboard itself).
 */
export function keysymForChar(ch: string): number | null {
  const cp = ch.codePointAt(0);
  if (cp === undefined) return null;
  if (ch === '\n' || ch === '\r') return XK.Return;
  if (ch === '\t') return XK.Tab;
  if (cp < 0x20 || (cp >= 0x7f && cp < 0xa0)) return null;
  if (cp <= 0xff) return cp;
  return 0x01000000 + cp;
}
