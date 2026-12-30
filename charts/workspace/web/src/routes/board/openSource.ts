import { currentPath, currentSearch, navigate } from '../../store/router';
import { selectBoard } from '../../store/boards';
import { FACTORY_PATH, sourcePath } from '../../store/factoryView';

/** True when the address already opens this source: `/board?board=<id>`, or
 *  the same on the `/factory` alias. */
function addressNames(boardId: string): boolean {
  const path = currentPath.value;
  if (path !== FACTORY_PATH && path !== '/factory') return false;
  return new URLSearchParams(currentSearch.value).get('board') === boardId;
}

/** Open one Factory source from anywhere on the page. The address changes with
 *  it, so a refresh or a copied link opens the same source. */
export function openSource(boardId: string): void {
  // Pushing the address it already has would only add a history entry that
  // Back steps through to the same page.
  if (!addressNames(boardId)) navigate(sourcePath(boardId));
  // Also directly: when the address already names this source but another one
  // is open, the navigation alone changes nothing.
  void selectBoard(boardId);
}
