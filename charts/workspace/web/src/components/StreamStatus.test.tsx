import { act, render, screen } from '@testing-library/preact';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { StreamStatus, SHOW_AFTER_MS, CONNECTED_FOR_MS } from './StreamStatus';
import { eventStreamState } from '../api/events';

beforeEach(() => {
  vi.useFakeTimers();
  eventStreamState.value = 'connected';
});
afterEach(() => {
  vi.useRealTimers();
  eventStreamState.value = 'idle';
});

function set(v: typeof eventStreamState.value) {
  act(() => {
    eventStreamState.value = v;
  });
}
function wait(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

describe('StreamStatus (#1141)', () => {
  it('shows nothing while connected or on first connect', () => {
    const { container } = render(<StreamStatus />);
    expect(container.textContent).toBe('');
    set('connecting');
    wait(10_000);
    expect(container.textContent).toBe('');
  });

  it('a brief drop (the routine lifetime-cap reconnect) shows nothing', () => {
    const { container } = render(<StreamStatus />);
    set('reconnecting');
    wait(SHOW_AFTER_MS - 100);
    set('connected');
    wait(10_000);
    expect(container.textContent).toBe('');
  });

  it('shows Reconnecting… during a real outage, then Connected briefly, then nothing', () => {
    const { container } = render(<StreamStatus />);
    set('reconnecting');
    wait(SHOW_AFTER_MS);
    expect(screen.getByRole('status')).toHaveTextContent('Reconnecting…');
    expect(screen.getByRole('status')).toHaveAttribute('aria-label', 'Live updates: reconnecting');
    wait(60_000);
    expect(screen.getByRole('status')).toHaveTextContent('Reconnecting…');
    set('connected');
    expect(screen.getByRole('status')).toHaveTextContent('Connected');
    wait(CONNECTED_FOR_MS);
    expect(container.textContent).toBe('');
  });

  it('hides when the stream is torn down (idle)', () => {
    const { container } = render(<StreamStatus />);
    set('reconnecting');
    wait(SHOW_AFTER_MS);
    set('idle');
    expect(container.textContent).toBe('');
  });
});
