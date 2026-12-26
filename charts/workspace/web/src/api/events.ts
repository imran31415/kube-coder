import { signal } from '@preact/signals';
import { withOauthPrefix } from './client';

/**
 * Client for the backend `/api/events` Server-Sent Events stream (issue #93).
 *
 * A single shared EventSource is opened the first time something subscribes
 * and closed when the last subscriber leaves (ref-counted). EventSource's
 * built-in reconnection handles network drops; a stream the browser closes for
 * good (an HTTP error, a sign-in redirect) is reopened here with backoff
 * (#1141). Named events fan out to subscribers; `eventStreamConnected` lets the polling
 * stores fall back to a slow safety poll when the stream is up and resume
 * normal polling when it's down.
 *
 * Auth: EventSource can't send a Bearer header, so it relies on the same
 * cookie/ingress auth the SPA was served with — hence withOauthPrefix(), the
 * same prefix the rest of the API client uses.
 */

export const eventStreamConnected = signal(false);

export interface DashboardEvent {
  type: string;
  data: Record<string, unknown>;
}

type Handler = (ev: DashboardEvent) => void;

// Event names the backend emits. Add new ones here once the server publishes
// them (see EventBroker.publish in server.py).
const EVENT_TYPES = [
  'task.created',
  'task.status',
  'trigger.fired',
  'memory.changed',
  'skills.changed',
  'gateway.preview',
  'projects.changed',
  'feed.item',
  'devcontainer.changed',
  'boards.changed',
  'boards.run',
  'boards.request',
  'boards.review',
  // Security scans (#726). A scan rewrites its findings as it works, so the
  // live view is driven by these rather than by polling a long-running job.
  'scan.status',
  'scan.finding',
  'scan.usage',
  'scan.done',
];

/**
 * Where the shared stream is, for the "Reconnecting…" indicator (#1141).
 *   idle          nothing subscribed, no stream
 *   connecting    first connection of this page, not greeted yet
 *   connected     the server sent `ready`
 *   reconnecting  the stream dropped and is being reopened
 */
export type EventStreamState = 'idle' | 'connecting' | 'connected' | 'reconnecting';
export const eventStreamState = signal<EventStreamState>('idle');

// EventSource.CLOSED, spelled out so it also works where the global is absent.
const ES_CLOSED = 2;
// Backoff for reopening a stream the browser gave up on: 1s, 2s, 4s … 30s.
const RETRY_BASE_MS = 1_000;
const RETRY_MAX_MS = 30_000;

let es: EventSource | null = null;
const handlers = new Set<Handler>();
// Consecutive failed (re)opens since the last `ready`; drives the backoff.
let failures = 0;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
// Set once the page has had a live stream, so a later drop reads as
// "reconnecting" rather than the first "connecting".
let everConnected = false;
// Called when the browser closes the stream for good. A redirect to sign-in
// or an error page closes it, and EventSource never says which, so the owner
// (resume.ts) re-checks the session. Kept as a hook to avoid an import cycle.
let onGaveUp: (() => void) | null = null;

/** Register the "stream closed for good" hook (see onGaveUp above). */
export function setEventStreamGaveUpHandler(fn: (() => void) | null): void {
  onGaveUp = fn;
}

export function retryDelayMs(attempt: number): number {
  const base = Math.min(RETRY_MAX_MS, RETRY_BASE_MS * 2 ** Math.max(0, attempt - 1));
  // ±20% jitter so many tabs do not reconnect in lockstep after a restart.
  return Math.round(base * (0.8 + Math.random() * 0.4));
}

function dispatch(type: string, raw: string): void {
  let data: Record<string, unknown> = {};
  try {
    data = raw ? (JSON.parse(raw) as Record<string, unknown>) : {};
  } catch {
    /* malformed frame — deliver an empty payload rather than throw */
  }
  for (const h of [...handlers]) {
    try {
      h({ type, data });
    } catch {
      /* a bad subscriber must not break delivery to the others */
    }
  }
}

function clearRetry(): void {
  if (retryTimer !== null) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
}

function markDown(): void {
  eventStreamConnected.value = false;
  if (handlers.size > 0) eventStreamState.value = everConnected ? 'reconnecting' : 'connecting';
}

function scheduleReopen(): void {
  if (retryTimer !== null || handlers.size === 0) return;
  failures += 1;
  retryTimer = setTimeout(() => {
    retryTimer = null;
    open();
  }, retryDelayMs(failures));
}

function open(): void {
  if (es) return;
  if (typeof EventSource === 'undefined') return; // SSR / jsdom / unsupported
  clearRetry();
  const source = new EventSource(withOauthPrefix('/api/events'), { withCredentials: true });
  es = source;
  eventStreamState.value = everConnected ? 'reconnecting' : 'connecting';
  source.addEventListener('ready', () => {
    if (es !== source) return;
    failures = 0;
    everConnected = true;
    eventStreamConnected.value = true;
    eventStreamState.value = 'connected';
  });
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (e) => {
      if (es === source) dispatch(type, (e as MessageEvent).data);
    });
  }
  // Server closed the stream gracefully (lifetime cap) — mark disconnected;
  // EventSource will reconnect on its own and fire `ready` again.
  source.addEventListener('end', () => {
    if (es === source) markDown();
  });
  source.onerror = () => {
    if (es !== source) return;
    markDown();
    // A plain network drop leaves readyState CONNECTING and the browser
    // retries by itself. A non-200 reply or a non-event-stream body (a 502
    // while the pod restarts, the oauth2 302 once the session ends, an
    // ingress error page) sets it to CLOSED, and the browser never tries
    // again. Before #1141 nothing noticed, so live updates stopped for good
    // until a full reload. Reopen it ourselves, with backoff.
    if (source.readyState === ES_CLOSED) {
      source.close();
      es = null;
      scheduleReopen();
      onGaveUp?.();
    }
  };
}

function close(): void {
  clearRetry();
  if (es) {
    es.close();
    es = null;
  }
  failures = 0;
  eventStreamConnected.value = false;
  eventStreamState.value = 'idle';
}

/**
 * Drop the current stream (if any) and open a fresh one now, skipping any
 * backoff wait. Used when the tab comes back from sleep, the bfcache or the
 * network returning (#1141), when an OPEN-looking connection may be dead.
 * Does nothing while no one is subscribed.
 */
export function reconnectEventStream(): void {
  if (handlers.size === 0) return;
  clearRetry();
  if (es) {
    es.close();
    es = null;
  }
  eventStreamConnected.value = false;
  open();
}

/**
 * Subscribe to dashboard events. Opens the shared stream on the first
 * subscriber. Returns an unsubscribe fn that closes the stream when the last
 * subscriber leaves.
 */
export function subscribeEvents(handler: Handler): () => void {
  handlers.add(handler);
  if (handlers.size === 1) open();
  return () => {
    handlers.delete(handler);
    if (handlers.size === 0) close();
  };
}

// Exposed for tests.
export function _resetEventStreamForTest(): void {
  handlers.clear();
  close();
  everConnected = false;
  onGaveUp = null;
}
