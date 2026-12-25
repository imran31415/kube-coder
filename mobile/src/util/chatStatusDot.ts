/**
 * The status dot beside each chat in the Hypervisor chat list (#1124).
 *
 * A chat with a live turn gets a green dot that blinks, so a running chat is
 * unmistakable among several; every other status is a still dot. Pure so the
 * node-side vitest can pin it; components/ChatStatusDot.tsx draws it.
 */

/** Theme colour key for the fill (src/theme.ts `colors`). Kept as a key, not a
 *  hex, so this module never imports react-native (the vitest runs in node). */
export type ChatDotTone = 'success' | 'waiting' | 'error' | 'killed';

export interface ChatDot {
  /** Fill colour, as a `colors` key. */
  tone: ChatDotTone;
  /** Animate it (an opacity + scale loop), unless the OS asks for reduced motion. */
  blink: boolean;
  /** Soft halo, as on the web's --glow-* dots. */
  glow: boolean;
  /** The status in words, for the row's accessibilityLabel. */
  label: string;
}

/** How often the chat list re-reads thread status while it is on screen. */
export const CHAT_LIST_POLL_MS = 5000;

export function chatStatusDot(status: string | undefined | null): ChatDot {
  switch (status) {
    case 'running':
      return { tone: 'success', blink: true, glow: true, label: 'running' };
    case 'waiting-for-input':
    case 'waiting_input':
    case 'waiting':
      return { tone: 'waiting', blink: false, glow: false, label: 'waiting for input' };
    case 'error':
      return { tone: 'error', blink: false, glow: false, label: 'error' };
    default:
      return { tone: 'killed', blink: false, glow: false, label: 'idle' };
  }
}

/** A chat row's spoken name: its title, its status, then the meta line. */
export function chatRowLabel(title: string, status: string | undefined | null, meta: string): string {
  return [title || 'New chat', chatStatusDot(status).label, meta].filter(Boolean).join(', ');
}

/**
 * Poll the chat list only while someone can see it: the sheet is open, the
 * screen is focused and the window/app is in the foreground. Closing the sheet
 * or backgrounding the app adds no polling.
 */
export function chatListPolls(sheetOpen: boolean, focused: boolean, visible: boolean): boolean {
  return sheetOpen && focused && visible;
}

/** Whether a fresh thread list differs from the one on screen — an unchanged
 *  poll must not queue a re-render (#833). */
export function threadListChanged<T>(prev: readonly T[], next: readonly T[]): boolean {
  if (prev.length !== next.length) return true;
  return JSON.stringify(prev) !== JSON.stringify(next);
}
