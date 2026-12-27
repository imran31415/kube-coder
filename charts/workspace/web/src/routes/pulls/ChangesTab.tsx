import { useState } from 'preact/hooks';
import { getPullFiles, type PullFile } from '../../api/pulls';
import { Icon } from '../../components/Icon';
import { Loaded } from './Loaded';

/** GitHub's word for what happened to a file, where it is worth saying. */
const STATUS_WORD: Record<string, string> = {
  added: 'New',
  removed: 'Deleted',
  renamed: 'Renamed',
};

/** The changed files. A file opens to show its diff. */
export function ChangesTab({ repo, number }: { repo: string; number: number }) {
  return (
    <Loaded what="the changed files" load={(fresh) => getPullFiles(repo, number, fresh)}>
      {(data) =>
        data.files.length === 0 ? (
          <p class="pulls-hint muted">No changed files.</p>
        ) : (
          <>
            <ul class="pulls-list">
              {data.files.map((file) => (
                <FileRow key={file.path} file={file} />
              ))}
            </ul>
            {data.truncated && (
              <p class="pulls-hint muted">
                Showing the first {data.files.length} files. The rest are on GitHub.
              </p>
            )}
          </>
        )
      }
    </Loaded>
  );
}

function FileRow({ file }: { file: PullFile }) {
  const [open, setOpen] = useState(false);
  return (
    <li>
      <button
        type="button"
        class="pull-row pulls-file"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14} />
        <span class="pulls-file-path">{file.path}</span>
        {STATUS_WORD[file.status] && <span class="muted">{STATUS_WORD[file.status]}</span>}
        <span class="pulls-file-counts">
          <span class="pulls-added">+{file.additions}</span>
          <span class="pulls-removed">−{file.deletions}</span>
        </span>
      </button>
      {open &&
        (file.patch ? (
          <pre class="pulls-diff" tabIndex={0} aria-label={`Changes in ${file.path}`}>
            {file.patch}
            {file.patch_cut ? '\n[Diff truncated]' : ''}
          </pre>
        ) : (
          <p class="pulls-hint pulls-diff-none muted">
            {file.patch_cut
              ? 'This diff is too large to show here.'
              : 'No text changes to show for this file.'}
          </p>
        ))}
    </li>
  );
}
