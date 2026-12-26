import { Component, type ComponentChildren } from 'preact';
import { EmptyState } from './primitives/EmptyState';
import { Button } from './primitives/Button';
import { isOffline, reloadForStaleChunk } from '../util/chunkReload';

interface Props {
  children?: ComponentChildren;
}
interface State {
  error: unknown;
  /** The browser was offline when the route failed. */
  offline: boolean;
}

/**
 * Catches a route that fails to load or render, so the page shows why and a
 * way out instead of an empty main pane (#1141). The usual causes:
 *   - a chunk that is gone after a redeploy, when lazyRoute's one guarded
 *     reload was already spent; a reload picks up the new build;
 *   - a chunk that failed because the browser was offline. lazyRoute does not
 *     reload then (it would land on the browser's offline page), so this
 *     boundary waits for `online` and reloads by itself. preact's `lazy`
 *     caches the rejection, so a reload is the only way to retry the import.
 * Shell keys this by route, so moving to another route starts clean.
 */
export class RouteErrorBoundary extends Component<Props, State> {
  state: State = { error: null, offline: false };

  static getDerivedStateFromError(error: unknown): Partial<State> {
    return { error: error ?? new Error('Unknown error'), offline: isOffline() };
  }

  private onOnline = () => {
    if (this.state.error && this.state.offline) reloadForStaleChunk();
  };

  componentDidMount(): void {
    window.addEventListener('online', this.onOnline);
  }

  componentWillUnmount(): void {
    window.removeEventListener('online', this.onOnline);
  }

  componentDidCatch(error: unknown): void {
    // Keep it in the console for whoever opens devtools.
    console.error('[route] failed to load', error);
  }

  render() {
    if (!this.state.error) return this.props.children;
    const { offline } = this.state;
    return (
      <div class="route route-error" role="alert">
        <EmptyState
          title="This page didn't load"
          description={
            offline
              ? "You're offline. It will load by itself when the connection is back."
              : 'The dashboard may have been updated while this tab was open. Reloading fetches the current version.'
          }
          action={
            <Button variant="primary" onClick={() => window.location.reload()}>
              Reload
            </Button>
          }
        />
      </div>
    );
  }
}
