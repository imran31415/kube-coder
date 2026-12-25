/** The Hypervisor chat list's status dot (#1124). */
import { describe, expect, it } from 'vitest';
import {
  CHAT_LIST_POLL_MS,
  chatListPolls,
  chatRowLabel,
  chatStatusDot,
  threadListChanged,
} from './chatStatusDot';

describe('chatStatusDot', () => {
  it('blinks a green dot for a running chat', () => {
    expect(chatStatusDot('running')).toEqual({ tone: 'success', blink: true, glow: true, label: 'running' });
  });

  it('holds every other status still and never green', () => {
    for (const s of ['idle', 'error', 'waiting-for-input', 'unknown', '', undefined, null]) {
      const d = chatStatusDot(s);
      expect(d.blink).toBe(false);
      expect(d.tone).not.toBe('success');
    }
    expect(chatStatusDot('idle').tone).toBe('killed');
    expect(chatStatusDot('error').tone).toBe('error');
    expect(chatStatusDot('waiting-for-input').tone).toBe('waiting');
  });
});

describe('chatRowLabel', () => {
  it('says the status between the title and the meta line', () => {
    expect(chatRowLabel('Ship it', 'running', 'claude · 2m')).toBe('Ship it, running, claude · 2m');
    expect(chatRowLabel('', 'idle', '')).toBe('New chat, idle');
  });
});

describe('chatListPolls', () => {
  it('polls only while the sheet is open on a focused, visible screen', () => {
    expect(chatListPolls(true, true, true)).toBe(true);
    expect(chatListPolls(false, true, true)).toBe(false); // sheet closed
    expect(chatListPolls(true, false, true)).toBe(false); // another tab
    expect(chatListPolls(true, true, false)).toBe(false); // app backgrounded
  });

  it('uses a modest interval', () => {
    expect(CHAT_LIST_POLL_MS).toBeGreaterThanOrEqual(3000);
    expect(CHAT_LIST_POLL_MS).toBeLessThanOrEqual(10000);
  });
});

describe('threadListChanged', () => {
  const a = [{ id: '1', status: 'idle' }];
  it('ignores an identical poll and sees a status flip', () => {
    expect(threadListChanged(a, [{ id: '1', status: 'idle' }])).toBe(false);
    expect(threadListChanged(a, [{ id: '1', status: 'running' }])).toBe(true);
    expect(threadListChanged(a, [])).toBe(true);
  });
});
