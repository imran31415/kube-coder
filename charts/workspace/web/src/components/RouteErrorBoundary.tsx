import { Component, type ComponentChildren } from 'preact';
import { EmptyState } from './primitives/EmptyState';
import { Button } from './primitives/Button';

interface Props {
  children?: ComponentChildren;
}
interface State {
  error: unknown;
}

/**
 * Catches a route that fails to load or render, so the page shows why and a
 * way out instead of an empty main pane (#1141). The usual cause is a chunk
 * that is gone after a redeploy when lazyRoute's one guarded reload was
 * already spent; a reload picks up the new build. Shell keys this by route,
 * so moving to another route starts clean.
 */
export class RouteErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: unknown): State {
    return { error: error ?? new Error('Unknown error') };
  }

  componentDidCatch(error: unknown): void {
    // Keep it in the console for whoever opens devtools.
    console.error('[route] failed to load', error);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div class="route route-error" role="alert">
        <EmptyState
          title="This page didn't load"
          description="The dashboard may have been updated while this tab was open. Reloading fetches the current version."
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
