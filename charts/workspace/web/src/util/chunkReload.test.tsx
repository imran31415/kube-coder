import { render, screen, waitFor } from '@testing-library/preact';
import { Component, type ComponentChildren } from 'preact';
import { Suspense } from 'preact/compat';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  lazyRoute,
  reloadForStaleChunk,
  installStaleChunkHandler,
  RELOAD_GUARD_KEY,
  RELOAD_GUARD_MS,
  _setReloadForTest,
} from './chunkReload';
import { RouteErrorBoundary } from '../components/RouteErrorBoundary';

const staleChunk = () =>
  Promise.reject(new TypeError('Failed to fetch dynamically imported module: /next/assets/index-OLD.js'));

let reload: ReturnType<typeof vi.fn<() => void>>;
beforeEach(() => {
  sessionStorage.clear();
  reload = vi.fn<() => void>();
  _setReloadForTest(reload);
});
afterEach(() => {
  _setReloadForTest(null);
  sessionStorage.clear();
  vi.restoreAllMocks();
});

function Mount({ C }: { C: preact.ComponentType }) {
  return (
    <RouteErrorBoundary>
      <Suspense fallback={<div data-testid="loading" />}>
        <C />
      </Suspense>
    </RouteErrorBoundary>
  );
}

describe('stale chunk recovery (#1141)', () => {
  it('reloads once, and the loop guard refuses a second reload right after', () => {
    expect(reloadForStaleChunk()).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(Number(sessionStorage.getItem(RELOAD_GUARD_KEY))).toBeGreaterThan(0);
    // Same page, another failure: the reload is already under way.
    expect(reloadForStaleChunk()).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    // The reloaded page (fresh module state) fails again at once: refuse.
    _setReloadForTest(reload);
    expect(reloadForStaleChunk()).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('allows another reload once the guard window has passed', () => {
    sessionStorage.setItem(RELOAD_GUARD_KEY, String(Date.now() - RELOAD_GUARD_MS - 1));
    expect(reloadForStaleChunk()).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('does not reload when the guard cannot be recorded', () => {
    const spy = vi.spyOn(sessionStorage, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    try {
      expect(reloadForStaleChunk()).toBe(false);
      expect(reload).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  });

  it('a failed lazy route import reloads the page and keeps the loading state up', async () => {
    const C = lazyRoute(staleChunk);
    render(<Mount C={C} />);
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('loading')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('when the guard refuses, the route shows an error with a Reload button, not a blank pane', async () => {
    sessionStorage.setItem(RELOAD_GUARD_KEY, String(Date.now()));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const C = lazyRoute(staleChunk);
    render(<Mount C={C} />);
    expect(await screen.findByRole('alert')).toHaveTextContent("This page didn't load");
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
    expect(reload).not.toHaveBeenCalled();
    // Not an offline failure: coming online is no reason to reload.
    window.dispatchEvent(new Event('online'));
    expect(reload).not.toHaveBeenCalled();
  });

  it('a route that loads renders normally', async () => {
    const C = lazyRoute(async () => () => <p>route body</p>);
    render(<Mount C={C} />);
    expect(await screen.findByText('route body')).toBeInTheDocument();
    expect(reload).not.toHaveBeenCalled();
  });

  it('vite:preloadError starts the guarded reload', () => {
    installStaleChunkHandler();
    window.dispatchEvent(new Event('vite:preloadError'));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('does not reload while the browser is offline, and leaves no guard behind', () => {
    const spy = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    try {
      expect(reloadForStaleChunk()).toBe(false);
      expect(reload).not.toHaveBeenCalled();
      expect(sessionStorage.getItem(RELOAD_GUARD_KEY)).toBeNull();
    } finally {
      spy.mockRestore();
    }
    // Back online, the next failure may reload: the offline one spent nothing.
    expect(reloadForStaleChunk()).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('a route that fails while offline shows the error, then retries by itself once back online', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    const C = lazyRoute(staleChunk);
    render(<Mount C={C} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('offline');
    expect(reload).not.toHaveBeenCalled();
    online.mockReturnValue(true);
    window.dispatchEvent(new Event('online'));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('leaves an ordinary render error alone (it propagates exactly as it did before #1141)', async () => {
    // A widget inside a route that throws on a bad payload must not blank the
    // whole route: before the boundary existed that error escaped and the
    // rest of the page kept working, and it still must.
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const caughtAbove: unknown[] = [];
    class Outer extends Component<{ children?: ComponentChildren }, { failed: boolean }> {
      state = { failed: false };
      componentDidCatch(e: unknown) {
        caughtAbove.push(e);
        this.setState({ failed: true });
      }
      render() {
        return this.state.failed ? <p>outer caught it</p> : this.props.children;
      }
    }
    const Broken = (): null => {
      throw new TypeError("Cannot read properties of undefined (reading 'length')");
    };
    const C = lazyRoute(async () => Broken);
    render(
      <Outer>
        <Mount C={C} />
      </Outer>,
    );
    expect(await screen.findByText('outer caught it')).toBeInTheDocument();
    expect(caughtAbove).toHaveLength(1);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(reload).not.toHaveBeenCalled();
  });
});
