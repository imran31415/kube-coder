import type { ComponentChildren } from 'preact';
import { navigate, routeHref } from '../store/router';

/**
 * A link to another page of the dashboard. A real <a>, so a modifier or
 * middle click still opens a new tab; a plain click navigates in place.
 */
export function AppLink({ path, class: klass, title, children }: {
  path: string;
  class?: string;
  title?: string;
  children: ComponentChildren;
}) {
  return (
    <a
      class={klass}
      href={routeHref(path)}
      title={title}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        e.preventDefault();
        navigate(path);
      }}
    >
      {children}
    </a>
  );
}
