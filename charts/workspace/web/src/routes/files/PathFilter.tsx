import { useState } from 'preact/hooks';
import { Input } from '../../components/primitives/Input';
import { WORKSPACE_HOME, toWorkspaceRel } from '../../util/workspacePaths';

/** The box's id, so a <label for> elsewhere on the page can focus it. */
export const FILTER_INPUT_ID = 'files-filter';

/**
 * Filter + jump box for the Files page (#940). Typing filters the folder on
 * screen; Enter on an absolute path (`/home/dev/...`) opens it; Esc clears.
 * A path outside the workspace gets a one-line reason instead of nothing.
 */
export function PathFilter({ value, onChange, onJump }: {
  value: string;
  onChange: (value: string) => void;
  onJump: (rel: string) => void;
}) {
  const [error, setError] = useState<string | null>(null);

  function onKeyDown(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      onChange('');
      setError(null);
      return;
    }
    if (e.key !== 'Enter' || !value.trim().startsWith('/')) return;
    e.preventDefault();
    const rel = toWorkspaceRel(value);
    if (rel === null) {
      setError(`Only paths inside ${WORKSPACE_HOME} can be opened.`);
      return;
    }
    setError(null);
    onChange('');
    onJump(rel);
  }

  return (
    <div class="files-filter">
      <Input
        id={FILTER_INPUT_ID}
        type="search"
        fullWidth
        value={value}
        placeholder={`Filter this folder, or paste a ${WORKSPACE_HOME} path`}
        aria-label="Filter this folder or open a path"
        aria-invalid={error ? true : undefined}
        autocomplete="off"
        spellcheck={false}
        onInput={(e) => {
          onChange((e.target as HTMLInputElement).value);
          setError(null);
        }}
        onKeyDown={onKeyDown}
      />
      {error && <p class="files-filter-error" role="alert">{error}</p>}
    </div>
  );
}
