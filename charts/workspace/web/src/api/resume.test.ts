import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest';
import { subscribeEvents, eventStreamState, _resetEventStreamForTest } from './events';
import { installResumeHandlers, RESUME_AFTER_MS } from './resume';
import { _resetAuthRedirectForTest } from './client';

class MockEventSource {
  static instances: MockEventSource[] = [];
  readyState = 0;
  closed = false;
  onerror: ((e: unknown) => void) | null = null;
  private listeners: Record<string, (() => void)[]> = {};
  constructor(public url: string) {
    MockEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: () => void) {
    (this.listeners[type] ||= []).push(cb);
  }
  emit(type: string) {
    if (type === 'ready') this.readyState = 1;
    (this.listeners[type] || []).forEach((cb) => cb());
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
}

const realFetch = globalThis.fetch;
let fetchMock: ReturnType<typeof vi.fn>;
let sessionReply: { status: number; type?: ResponseType } = { status: 200 };
let hrefSet: string[] = [];
let visibility: DocumentVisibilityState = 'visible';
let uninstall: () => void = () => {};

function setVisibility(v: DocumentVisibilityState) {
  visibility = v;
  document.dispatchEvent(new Event('visibilitychange'));
}

/** Let checkSession's fetch promise settle. */
async function settle() {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

beforeEach(() => {
  vi.useFakeTimers();
  MockEventSource.instances = [];
  (globalThis as unknown as { EventSource: unknown }).EventSource = MockEventSource;
  (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__ = '/oauth';
  _resetEventStreamForTest();
  _resetAuthRedirectForTest();
  sessionReply = { status: 200 };
  fetchMock = vi.fn(async () => ({
    ok: sessionReply.status >= 200 && sessionReply.status < 300,
    status: sessionReply.status,
    type: sessionReply.type ?? 'basic',
  }));
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  visibility = 'visible';
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
  hrefSet = [];
  const loc = window.location;
  vi.spyOn(window, 'location', 'get').mockReturnValue(
    new Proxy(loc, {
      set(_t, prop, value) {
        if (prop === 'href') hrefSet.push(String(value));
        return true;
      },
      get(t, prop) {
        const v = Reflect.get(t, prop, t);
        return typeof v === 'function' ? v.bind(t) : v;
      },
    }),
  );
  uninstall = installResumeHandlers();
  subscribeEvents(() => {});
  MockEventSource.instances[0].emit('ready');
});

afterEach(() => {
  uninstall();
  _resetEventStreamForTest();
  globalThis.fetch = realFetch;
  delete (globalThis as unknown as { EventSource?: unknown }).EventSource;
  delete (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('resume after idle (#1141)', () => {
  it('returning to the tab after a long absence re-checks the session and reopens the stream', async () => {
    setVisibility('hidden');
    vi.advanceTimersByTime(RESUME_AFTER_MS + 1);
    setVisibility('visible');
    await settle();
    expect(fetchMock).toHaveBeenCalledWith('/oauth/api/mode', expect.objectContaining({ redirect: 'manual' }));
    expect(MockEventSource.instances).toHaveLength(2);
    expect(MockEventSource.instances[0].closed).toBe(true);
    expect(eventStreamState.value).toBe('reconnecting');
    MockEventSource.instances[1].emit('ready');
    expect(eventStreamState.value).toBe('connected');
  });

  it('a quick tab switch with a healthy stream does nothing', async () => {
    setVisibility('hidden');
    vi.advanceTimersByTime(5_000);
    setVisibility('visible');
    await settle();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it('a quick tab switch while the stream is down reconnects at once', async () => {
    MockEventSource.instances[0].readyState = 2;
    MockEventSource.instances[0].onerror?.(new Event('error'));
    await settle();
    fetchMock.mockClear(); // the gave-up hook's own session check
    setVisibility('hidden');
    setVisibility('visible');
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('coming back online reconnects', async () => {
    window.dispatchEvent(new Event('online'));
    await settle();
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('a bfcache restore (pageshow persisted) reconnects; a normal pageshow does not', async () => {
    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false }));
    await settle();
    expect(MockEventSource.instances).toHaveLength(1);
    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    await settle();
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('a system sleep with the tab visible (late timer) reconnects', async () => {
    // Timers do not run while the machine sleeps: the wall clock jumps.
    vi.setSystemTime(Date.now() + 5 * 60_000);
    vi.advanceTimersByTime(10_000);
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('an expired session goes to sign in and does not reopen the stream', async () => {
    sessionReply = { status: 0, type: 'opaqueredirect' };
    window.dispatchEvent(new Event('online'));
    await settle();
    expect(hrefSet).toHaveLength(1);
    expect(hrefSet[0]).toMatch(/^\/oauth2\/start\?rd=/);
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it('a stream closed by a sign-in redirect re-checks the session and goes to sign in', async () => {
    sessionReply = { status: 0, type: 'opaqueredirect' };
    MockEventSource.instances[0].readyState = 2;
    MockEventSource.instances[0].onerror?.(new Event('error'));
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(hrefSet).toHaveLength(1);
  });

  it('offline on resume still reopens the stream (the browser retries it) and never signs out', async () => {
    fetchMock.mockImplementation(async () => {
      throw new TypeError('Failed to fetch');
    });
    window.dispatchEvent(new Event('online'));
    await settle();
    expect(hrefSet).toEqual([]);
    expect(MockEventSource.instances).toHaveLength(2);
  });
});
