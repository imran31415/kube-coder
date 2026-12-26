import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  subscribeEvents,
  eventStreamConnected,
  eventStreamState,
  reconnectEventStream,
  retryDelayMs,
  setEventStreamGaveUpHandler,
  _resetEventStreamForTest,
} from './events';

/** Minimal EventSource stand-in — jsdom doesn't implement one. */
class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  withCredentials: boolean;
  closed = false;
  readyState = 0; // CONNECTING
  onerror: ((e: unknown) => void) | null = null;
  private listeners: Record<string, ((e: { data: string }) => void)[]> = {};

  constructor(url: string, opts?: { withCredentials?: boolean }) {
    this.url = url;
    this.withCredentials = !!opts?.withCredentials;
    MockEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: (e: { data: string }) => void) {
    (this.listeners[type] ||= []).push(cb);
  }
  emit(type: string, data = '{}') {
    (this.listeners[type] || []).forEach((cb) => cb({ data }));
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  /** The browser giving up for good: a non-200 reply, a 302 to sign-in, an
   *  ingress error page. readyState goes CLOSED and it never retries. */
  failHard() {
    this.readyState = 2;
    this.onerror?.(new Event('error'));
  }
  /** A plain network drop: the browser retries by itself. */
  failSoft() {
    this.readyState = 0;
    this.onerror?.(new Event('error'));
  }
}

beforeEach(() => {
  MockEventSource.instances = [];
  (globalThis as unknown as { EventSource: unknown }).EventSource = MockEventSource;
  _resetEventStreamForTest();
  eventStreamConnected.value = false;
});

afterEach(() => {
  _resetEventStreamForTest();
  delete (globalThis as unknown as { EventSource?: unknown }).EventSource;
});

describe('event stream client', () => {
  it('opens one EventSource on first subscribe, closes on last unsubscribe', () => {
    const unsub = subscribeEvents(() => {});
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.instances[0].withCredentials).toBe(true);
    unsub();
    expect(MockEventSource.instances[0].closed).toBe(true);
  });

  it('shares a single EventSource across multiple subscribers', () => {
    const u1 = subscribeEvents(() => {});
    const u2 = subscribeEvents(() => {});
    expect(MockEventSource.instances).toHaveLength(1);
    u1();
    expect(MockEventSource.instances[0].closed).toBe(false); // u2 still active
    u2();
    expect(MockEventSource.instances[0].closed).toBe(true);
  });

  it('marks connected on ready and disconnected on error/end', () => {
    subscribeEvents(() => {});
    const es = MockEventSource.instances[0];
    es.emit('ready');
    expect(eventStreamConnected.value).toBe(true);
    es.onerror?.(new Event('error'));
    expect(eventStreamConnected.value).toBe(false);
    es.emit('ready');
    es.emit('end');
    expect(eventStreamConnected.value).toBe(false);
  });

  it('dispatches task events with parsed JSON data', () => {
    const seen: unknown[] = [];
    subscribeEvents((ev) => seen.push(ev));
    MockEventSource.instances[0].emit(
      'task.status',
      JSON.stringify({ task_id: 't1', status: 'completed' }),
    );
    expect(seen).toEqual([
      { type: 'task.status', data: { task_id: 't1', status: 'completed' } },
    ]);
  });

  it('dispatches trigger.fired and memory.changed events', () => {
    const seen: string[] = [];
    subscribeEvents((ev) => seen.push(ev.type));
    const es = MockEventSource.instances[0];
    es.emit('trigger.fired', JSON.stringify({ trigger_type: 'cron', trigger_id: 'c1' }));
    es.emit('memory.changed', JSON.stringify({ op: 'upsert', namespace: 'user', key: 'x' }));
    expect(seen).toEqual(['trigger.fired', 'memory.changed']);
  });

  it('delivers an empty payload for malformed data without throwing', () => {
    const seen: unknown[] = [];
    subscribeEvents((ev) => seen.push(ev));
    MockEventSource.instances[0].emit('task.created', '{not json');
    expect(seen).toEqual([{ type: 'task.created', data: {} }]);
  });

  it('a throwing subscriber does not break delivery to others', () => {
    const seen: string[] = [];
    subscribeEvents(() => {
      throw new Error('boom');
    });
    subscribeEvents((ev) => seen.push(ev.type));
    MockEventSource.instances[0].emit('task.status', '{}');
    expect(seen).toEqual(['task.status']);
  });
});

describe('reopening a stream the browser closed (#1141)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, 'random').mockReturnValue(0.5); // no jitter
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('reopens a CLOSED EventSource with backoff and reports reconnecting → connected', () => {
    subscribeEvents(() => {});
    expect(eventStreamState.value).toBe('connecting');
    MockEventSource.instances[0].emit('ready');
    expect(eventStreamState.value).toBe('connected');

    // Dashboard server restarts: the reconnect gets a 502, so the browser
    // closes the stream for good.
    MockEventSource.instances[0].failHard();
    expect(MockEventSource.instances[0].closed).toBe(true);
    expect(eventStreamConnected.value).toBe(false);
    expect(eventStreamState.value).toBe('reconnecting');

    vi.advanceTimersByTime(999);
    expect(MockEventSource.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(MockEventSource.instances).toHaveLength(2);
    expect(eventStreamState.value).toBe('reconnecting');

    // Still down: the next attempt waits longer.
    MockEventSource.instances[1].failHard();
    vi.advanceTimersByTime(1999);
    expect(MockEventSource.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(MockEventSource.instances).toHaveLength(3);

    MockEventSource.instances[2].emit('ready');
    expect(eventStreamConnected.value).toBe(true);
    expect(eventStreamState.value).toBe('connected');

    // A later drop starts the backoff from the beginning again.
    MockEventSource.instances[2].failHard();
    vi.advanceTimersByTime(1000);
    expect(MockEventSource.instances).toHaveLength(4);
  });

  it('caps the backoff at 30s', () => {
    expect(retryDelayMs(1)).toBe(1000);
    expect(retryDelayMs(3)).toBe(4000);
    expect(retryDelayMs(20)).toBe(30000);
  });

  it('still delivers events on the reopened stream, and ignores the dead one', () => {
    const seen: string[] = [];
    subscribeEvents((ev) => seen.push(ev.type));
    const first = MockEventSource.instances[0];
    first.failHard();
    vi.advanceTimersByTime(1000);
    first.emit('task.status'); // stale listener on the closed source
    MockEventSource.instances[1].emit('task.created');
    expect(seen).toEqual(['task.created']);
  });

  it('leaves a soft network drop to the browser’s own retry', () => {
    subscribeEvents(() => {});
    MockEventSource.instances[0].emit('ready');
    MockEventSource.instances[0].failSoft();
    expect(eventStreamState.value).toBe('reconnecting');
    vi.advanceTimersByTime(60_000);
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.instances[0].closed).toBe(false);
    MockEventSource.instances[0].emit('ready');
    expect(eventStreamState.value).toBe('connected');
  });

  it('calls the gave-up hook so the session can be re-checked', () => {
    const gaveUp = vi.fn();
    setEventStreamGaveUpHandler(gaveUp);
    subscribeEvents(() => {});
    MockEventSource.instances[0].failSoft();
    expect(gaveUp).not.toHaveBeenCalled();
    MockEventSource.instances[0].failHard();
    expect(gaveUp).toHaveBeenCalledTimes(1);
  });

  it('cancels a pending reopen when the last subscriber leaves', () => {
    const unsub = subscribeEvents(() => {});
    MockEventSource.instances[0].failHard();
    unsub();
    expect(eventStreamState.value).toBe('idle');
    vi.advanceTimersByTime(60_000);
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it('reconnectEventStream swaps in a fresh stream at once, skipping the backoff', () => {
    subscribeEvents(() => {});
    MockEventSource.instances[0].emit('ready');
    MockEventSource.instances[0].failHard();
    // a 1s retry is now pending
    reconnectEventStream();
    expect(MockEventSource.instances).toHaveLength(2);
    expect(eventStreamState.value).toBe('reconnecting');
    // The cancelled retry does not open a third one.
    vi.advanceTimersByTime(60_000);
    expect(MockEventSource.instances).toHaveLength(2);

    // An OPEN-looking stream (dead after sleep) is replaced too.
    MockEventSource.instances[1].emit('ready');
    reconnectEventStream();
    expect(MockEventSource.instances[1].closed).toBe(true);
    expect(MockEventSource.instances).toHaveLength(3);
  });

  it('reconnectEventStream does nothing with no subscribers', () => {
    reconnectEventStream();
    expect(MockEventSource.instances).toHaveLength(0);
    expect(eventStreamState.value).toBe('idle');
  });
});
