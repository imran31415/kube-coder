import { render, waitFor } from '@testing-library/preact';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { App } from '../app';
import { navigate } from '../store/router';
import { _setReloadForTest } from '../util/chunkReload';

// The Files route's chunk is gone (the dashboard was redeployed while the tab
// sat idle). Reading the export rejects the route's dynamic import with the
// browser's chunk-load error.
vi.mock('./files/index', () => ({
  get FilesRoute() {
    throw new TypeError('Failed to fetch dynamically imported module: /next/assets/index-OLD.js');
  },
}));

let reload: ReturnType<typeof vi.fn<() => void>>;
beforeEach(() => {
  sessionStorage.clear();
  reload = vi.fn<() => void>();
  _setReloadForTest(reload);
});
afterEach(() => {
  _setReloadForTest(null);
  sessionStorage.clear();
});

describe('Shell with a stale route chunk (#1141)', () => {
  it('navigating to a route whose chunk is gone reloads the page instead of leaving it blank', async () => {
    await import('./tasks/index');
    navigate('/tasks', true);
    const { container } = render(<App />);
    navigate('/files');
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    // Until the reload lands, the loading state stays up (not an empty pane).
    expect(container.querySelector('.app-main .route-loading')).not.toBeNull();
    navigate('/tasks', true);
    // Renders the whole App (~3 s alone): the default 5 s is too tight on a
    // loaded runner.
  }, 20_000);
});
