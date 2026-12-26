import { useEffect, useState } from 'preact/hooks';
import { eventStreamState } from '../api/events';
import './StreamStatus.css';

/** A drop shorter than this (the server's routine lifetime-cap reconnect) shows nothing. */
export const SHOW_AFTER_MS = 2_500;
/** How long "Connected" stays up after a visible reconnect. */
export const CONNECTED_FOR_MS = 3_000;

type Shown = 'none' | 'reconnecting' | 'connected';

/**
 * Topbar pill for the live event stream (#1141): "Reconnecting…" while the
 * stream is down for more than a moment, then "Connected" briefly once it is
 * back. Hidden the rest of the time, so a healthy dashboard shows nothing.
 */
export function StreamStatus() {
  const state = eventStreamState.value;
  const [shown, setShown] = useState<Shown>('none');

  useEffect(() => {
    if (state === 'reconnecting') {
      if (shown === 'reconnecting') return;
      const t = setTimeout(() => setShown('reconnecting'), SHOW_AFTER_MS);
      return () => clearTimeout(t);
    }
    if (state === 'connected' && shown === 'reconnecting') {
      setShown('connected');
      return;
    }
    if (state !== 'connected' && shown !== 'none') setShown('none');
    return;
  }, [state, shown]);

  useEffect(() => {
    if (shown !== 'connected') return;
    const t = setTimeout(() => setShown('none'), CONNECTED_FOR_MS);
    return () => clearTimeout(t);
  }, [shown]);

  if (shown === 'none') return null;
  const reconnecting = shown === 'reconnecting';
  return (
    <span
      class={`stream-status stream-status-${shown}`}
      role="status"
      aria-live="polite"
      aria-label={reconnecting ? 'Live updates: reconnecting' : 'Live updates: connected'}
      title={
        reconnecting
          ? 'Live updates dropped. Reconnecting; views refresh by polling meanwhile.'
          : 'Live updates are back.'
      }
    >
      <span class="stream-status-dot" aria-hidden />
      <span class="stream-status-label">{reconnecting ? 'Reconnecting…' : 'Connected'}</span>
    </span>
  );
}
