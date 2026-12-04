/**
 * What a key press in the chat composer does (#936).
 *
 * In the desktop app — a hardware keyboard — Enter sends and Shift+Enter
 * breaks the line, as in every desktop chat. On a phone the on-screen keyboard's
 * Enter keeps inserting a newline; the send arrow is the way to send there.
 *
 * Pure (no react-native imports) so the node-side vitest walks every case. The
 * screen feeds it react-native-web's keydown (TextInput's onKeyPress receives
 * the React keyboard event: `key` / `shiftKey` on it, `isComposing` / `keyCode`
 * on its nativeEvent).
 */

export interface ComposerKey {
  key: string;
  shiftKey?: boolean;
  /** An IME composition is in progress (CJK input). */
  isComposing?: boolean;
  /** 229 is the keyCode browsers report for a key the IME is processing —
   *  some engines set it without isComposing. */
  keyCode?: number;
  /** Running in the desktop app (isDesktop()). */
  desktop: boolean;
  /** The send button would send now: no turn running and something to send. */
  canSend: boolean;
}

/**
 * - `send` — send the draft, and stop the key inserting a newline.
 * - `swallow` — do nothing: Enter would send, but a turn is running or the
 *   draft is empty, so neither send nor insert a newline.
 * - `default` — leave the key alone (typing, Shift+Enter, IME, phones).
 */
export type ComposerKeyAction = 'send' | 'swallow' | 'default';

export function composerKeyAction(k: ComposerKey): ComposerKeyAction {
  if (!k.desktop || k.key !== 'Enter' || k.shiftKey) return 'default';
  // Enter that confirms an IME candidate must never send a half-typed line.
  if (k.isComposing || k.keyCode === 229) return 'default';
  return k.canSend ? 'send' : 'swallow';
}

/** The yes/no the issue asks for: does this key press send the chat? */
export function shouldSendOnKey(k: ComposerKey): boolean {
  return composerKeyAction(k) === 'send';
}
