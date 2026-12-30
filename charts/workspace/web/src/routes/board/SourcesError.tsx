import { boardsError, refreshBoards } from '../../store/boards';
import { ErrorLine } from '../../components/ErrorLine';

/** Said in both views of the Factory page when the list of sources cannot be
 *  read. The rest of the page stays usable. */
export function SourcesError() {
  if (!boardsError.value) return null;
  return (
    <ErrorLine message="Couldn't load your sources." onAction={() => void refreshBoards()} />
  );
}
