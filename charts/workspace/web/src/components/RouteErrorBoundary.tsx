import { Component, type ComponentChildren } from 'preact';
import { EmptyState } from './primitives/EmptyState';
import { Button } from './primitives/Button';
import { ChunkLoadError, isOffline, reloadForStaleChunk } from '../util/chunkReload';

interface Props {
  children?: ComponentChildren;
}
interface State {
  error: unknown;
  /** The browser was offline when the route failed. */
  offline: boolean;
}

/**
 * Catches a route whose code failed to load, so the page shows why and a way
 * out instead of an empty main pane (#1141). It takes ChunkLoadError only:
 * any other error (a widget throwing on a bad payload) passes through to
 * whatever handled it before, because a component that does not set state in
 * componentDidCatch leaves the error unhandled in Preact. Taking those too
 * would swap a whole working route for this message. The causes it handles:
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
    if (!(error instanceof ChunkLoadError)) return; // not ours: let it propagate
    // Keep it in the console for whoever opens devtools.
    console.error('[route] failed to load', error);
    this.setState({ error, offline: isOffline() });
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
