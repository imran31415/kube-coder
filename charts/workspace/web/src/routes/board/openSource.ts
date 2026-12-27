import { navigate } from '../../store/router';
import { selectBoard } from '../../store/boards';
import { sourcePath } from '../../store/factoryView';

/** Open one Factory source from anywhere on the page. The address changes with
 *  it, so a refresh or a copied link opens the same source. */
export function openSource(boardId: string): void {
  navigate(sourcePath(boardId));
  // Also directly: when the address already names this source but another one
  // is open, the navigation alone changes nothing.
  void selectBoard(boardId);
}
