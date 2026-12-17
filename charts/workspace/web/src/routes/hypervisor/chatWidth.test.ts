import { afterEach, describe, expect, it, vi } from 'vitest';
import { WIDE_CHAT_KEY, reloadWideChat, setWideChat, wideChat } from './chatWidth';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  reloadWideChat();
});

describe('Full-width chat preference', () => {
  it('defaults off when nothing is stored', () => {
    localStorage.clear();
    reloadWideChat();
    expect(wideChat.value).toBe(false);
  });

  it('persists the toggle to localStorage and reads it back', () => {
    setWideChat(true);
    expect(wideChat.value).toBe(true);
    expect(localStorage.getItem(WIDE_CHAT_KEY)).toBe('1');
    reloadWideChat();
    expect(wideChat.value).toBe(true);

    setWideChat(false);
    expect(wideChat.value).toBe(false);
    expect(localStorage.getItem(WIDE_CHAT_KEY)).toBe('0');
    reloadWideChat();
    expect(wideChat.value).toBe(false);
  });

  it('still toggles for this page when storage is blocked', () => {
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(localStorage, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    expect(() => setWideChat(true)).not.toThrow();
    expect(wideChat.value).toBe(true);
    reloadWideChat();
    expect(wideChat.value).toBe(false);
  });
});
