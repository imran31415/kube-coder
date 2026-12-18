import { signal } from '@preact/signals';

// ── "Full width" chat preference ─────────────────────────────────────────────
// By default the conversation keeps a comfortable reading measure (~900px) on
// wide screens. Full width drops that cap for the transcript and the composer,
// for readers who'd rather use the whole pane (wide tables, long logs).

export const WIDE_CHAT_KEY = 'kc.hv.wideChat';

function readWideChatPref(): boolean {
  try {
    return localStorage.getItem(WIDE_CHAT_KEY) === '1';
  } catch {
    return false;
  }
}

/** Device-local presentation choice (like the speak-replies toggle), so it
 *  persists per browser rather than per workspace. Default off. */
export const wideChat = signal<boolean>(readWideChatPref());

export function setWideChat(on: boolean): void {
  wideChat.value = on;
  try {
    localStorage.setItem(WIDE_CHAT_KEY, on ? '1' : '0');
  } catch {
    /* private mode — the toggle still works for this page */
  }
}

/** Re-read the stored preference (tests; another tab changing it). */
export function reloadWideChat(): void {
  wideChat.value = readWideChatPref();
}
