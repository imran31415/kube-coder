/**
 * The Factory page has two views: the whole workspace (every agent) and one
 * Factory source. The URL decides which one is open, so every older link
 * keeps its meaning: `/mission` is the workspace view, `/board` a source.
 *
 * This holds the two paths and the view that was open last. It imports
 * nothing, so the menu can use it without loading either page.
 */
export type FactoryView = 'workspace' | 'factory';

export const WORKSPACE_PATH = '/mission';
export const FACTORY_PATH = '/board';

/** The link that opens one Factory source. */
export function sourcePath(boardId: string): string {
  return `${FACTORY_PATH}?board=${encodeURIComponent(boardId)}`;
}

const LAST_VIEW_KEY = 'kc.factoryView';

/** Remember the view the user is on, for the next click on "Factory". */
export function rememberFactoryView(view: FactoryView): void {
  try {
    localStorage.setItem(LAST_VIEW_KEY, view);
  } catch {
    /* private mode: the menu just opens the Factory view */
  }
}

/** Where the "Factory" menu entry goes: the view that was open last. */
export function factoryEntryPath(): string {
  try {
    return localStorage.getItem(LAST_VIEW_KEY) === 'workspace' ? WORKSPACE_PATH : FACTORY_PATH;
  } catch {
    return FACTORY_PATH;
  }
}
