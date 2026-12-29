import { useEffect, useState } from 'preact/hooks';
import { findFiles, type FileFindMatch } from '../../api/files';
import { navigate } from '../../store/router';
import { filesFindFromSearch, filesLocation } from '../../util/workspacePaths';

/**
 * `/files?find=<name>`: the search a chat link opens when the agent named a
 * file without its folder and the chat never touched it. One match opens it
 * straight away (replacing the search in history, so Back returns to chat);
 * several are offered as a picker; none says so.
 */
export type FileFindState =
  | { status: 'idle' }
  | { status: 'searching'; name: string }
  | { status: 'several'; name: string; matches: FileFindMatch[]; truncated: boolean }
  | { status: 'none'; name: string; truncated: boolean }
  | { status: 'error'; name: string; message: string };

export function useFileFind(search: string): FileFindState {
  const name = filesFindFromSearch(search);
  const [state, setState] = useState<FileFindState>(name ? { status: 'searching', name } : { status: 'idle' });

  useEffect(() => {
    if (!name) {
      setState({ status: 'idle' });
      return undefined;
    }
    let live = true;
    setState({ status: 'searching', name });
    findFiles(name)
      .then((r) => {
        if (!live) return;
        if (r.matches.length === 1) {
          navigate(filesLocation(r.matches[0].path), true);
          return;
        }
        setState(
          r.matches.length
            ? { status: 'several', name, matches: r.matches, truncated: r.truncated }
            : { status: 'none', name, truncated: r.truncated },
        );
      })
      .catch((err) => {
        if (live) setState({ status: 'error', name, message: err instanceof Error ? err.message : String(err) });
      });
    return () => {
      live = false;
    };
  }, [name]);

  return state;
}
