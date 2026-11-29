import { describe, expect, it } from 'vitest';
import { composerKeyAction, shouldSendOnKey, type ComposerKey } from './composerKeys';

const ENTER: ComposerKey = { key: 'Enter', desktop: true, canSend: true };

describe('composerKeyAction', () => {
  it('sends on Enter in the desktop app', () => {
    expect(composerKeyAction(ENTER)).toBe('send');
    expect(shouldSendOnKey(ENTER)).toBe(true);
  });

  it('leaves Shift+Enter to insert a newline', () => {
    expect(composerKeyAction({ ...ENTER, shiftKey: true })).toBe('default');
  });

  it('swallows Enter while a turn runs or the draft is empty', () => {
    expect(composerKeyAction({ ...ENTER, canSend: false })).toBe('swallow');
    expect(shouldSendOnKey({ ...ENTER, canSend: false })).toBe(false);
  });

  it('never sends while an IME composition is in progress', () => {
    expect(composerKeyAction({ ...ENTER, isComposing: true })).toBe('default');
    expect(composerKeyAction({ ...ENTER, keyCode: 229 })).toBe('default');
    expect(composerKeyAction({ ...ENTER, canSend: false, isComposing: true })).toBe('default');
  });

  it('keeps the phone behaviour: Enter is a newline', () => {
    expect(composerKeyAction({ ...ENTER, desktop: false })).toBe('default');
    expect(composerKeyAction({ ...ENTER, desktop: false, canSend: false })).toBe('default');
  });

  it('ignores every other key', () => {
    expect(composerKeyAction({ ...ENTER, key: 'a' })).toBe('default');
    expect(composerKeyAction({ ...ENTER, key: 'Tab' })).toBe('default');
  });
});
