import { useEffect, useRef, useState } from 'preact/hooks';
import {
  makeDirectory,
  uploadBatch,
  uploadZip,
  previewFile,
  downloadFile,
  deleteFile,
  renameFile,
  fileRawUrl,
  type FileEntry,
  type FilePreview,
} from '../../api/files';
import { vscodeUrl } from '../../api/tasks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { pushToast } from '../../store/ui';
import { pushUploadError, UPLOAD_REFUSAL_TTL_MS } from '../../store/uploadErrors';
import { metrics, refreshMetrics } from '../../store/metrics';
import { formatBytes } from '../../util/formatBytes';
import { MutatorOnly } from '../../components/MutatorOnly';
import { ConfirmDialog, PromptDialog } from '../../components/ConfirmDialog';
import { currentSearch, navigate } from '../../store/router';
import { WORKSPACE_HOME, baseName, filesLocation, parentDir } from '../../util/workspacePaths';
import { useFilesLocation } from './useFilesLocation';
import { useFileFind } from './useFileFind';
import { FindNotice, HiddenNotice, LoadErrorNotice, MissingNotice, SlowNotice } from './FilesNotice';
import { PathFilter } from './PathFilter';
import './files.css';

/** How full the managed upload storage is (#556). Only where a limit exists:
 *  older pods omit the section and a limit of 0 means there is no wall. */
function UploadUsageNote() {
  const uploads = metrics.value?.uploads;
  if (!uploads || !uploads.quota_bytes) return null;
  const tone = uploads.percent >= 90 ? 'danger' : uploads.percent >= 80 ? 'warn' : 'ok';
  return (
    <div
      class={`files-upload-usage files-upload-usage-${tone} mono`}
      role={tone === 'danger' ? 'alert' : undefined}
      title="Attachments and session uploads. Files you upload into your own folders are not counted."
    >
      Upload storage: {formatBytes(uploads.used_bytes)} of {formatBytes(uploads.quota_bytes)} used ({Math.round(uploads.percent)}%)
    </div>
  );
}

export function FilesRoute() {
  // The URL (`/files?path=…`) decides what is on screen (#940): browsing
  // writes the URL, the hook resolves and loads it.
  const { state, reload } = useFilesLocation(currentSearch.value);
  // `?find=<name>`: a chat link to a file named without its folder.
  const find = useFileFind(currentSearch.value);
  const dir = state.dir;
  const selected = state.file;
  // True while an upload, mkdir, rename or delete is running.
  const [busy, setBusy] = useState(false);
  const [mkdirOpen, setMkdirOpen] = useState(false);
  const [filter, setFilter] = useState('');
  // Preview pane: the fetched descriptor for the selected file.
  const [preview, setPreview] = useState<FilePreview | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  // Modal targets (null = closed). rename carries the entry; delete too.
  const [renameTarget, setRenameTarget] = useState<FileEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<FileEntry | null>(null);
  const selectedRow = useRef<HTMLTableRowElement>(null);

  const rel = (name: string) => (dir ? `${dir}/${name}` : name);

  useEffect(() => {
    void refreshMetrics();
  }, []);

  // A new folder starts unfiltered.
  useEffect(() => setFilter(''), [dir]);

  // The preview follows the selected file, whether a click or a deep link
  // chose it. `live` drops an answer that arrives after the selection moved on.
  useEffect(() => {
    setPreview(null);
    setPreviewErr(null);
    if (!selected) return undefined;
    let live = true;
    setPreviewBusy(true);
    previewFile(selected)
      .then((p) => { if (live) setPreview(p); })
      .catch((err) => { if (live) setPreviewErr(err instanceof Error ? err.message : String(err)); })
      .finally(() => { if (live) setPreviewBusy(false); });
    return () => { live = false; };
  }, [selected]);

  // A deep-linked file can sit far down a long folder: bring it into view.
  useEffect(() => {
    if (state.status === 'ready' && selected) selectedRow.current?.scrollIntoView?.({ block: 'nearest' });
  }, [state.status, selected]);

  /** Open a folder. A new history entry, so Back walks back up the trail. */
  function openDir(path: string) {
    navigate(filesLocation(path));
  }

  /** Select a file (or clear the selection) in the folder on screen. Replaces
   *  the history entry: the URL stays shareable without cluttering Back. */
  function selectFile(path: string | null) {
    navigate(filesLocation(path ?? dir), true);
  }

  function go(name: string, kind: FileEntry['kind']) {
    if (kind === 'dir') openDir(rel(name));
  }

  function goUp() {
    if (dir) openDir(parentDir(dir));
  }

  function closePreview() {
    selectFile(null);
  }

  async function onDownload(name: string) {
    try {
      await downloadFile(rel(name), name);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Download failed', { kind: 'danger' });
    }
  }

  // Combined progress for multi-file/folder uploads: null when idle.
  const [uploadProg, setUploadProg] = useState<{ done: number; total: number } | null>(null);

  /** Run a prepared batch (files or a whole folder) with bounded parallelism
   *  and a single combined progress counter + summary toast (issue #356). */
  async function runBatch(items: Array<{ file: File; destPath: string }>) {
    if (!items.length) return;
    setBusy(true);
    setUploadProg({ done: 0, total: items.length });
    try {
      const r = await uploadBatch(items, (done, total) => setUploadProg({ done, total }));
      if (r.failed.length) {
        pushToast(
          `Uploaded ${r.done}/${items.length} — failed: ${r.failed.map((f) => f.name).join(', ')}. ${r.failed[0].error}`,
          { kind: 'danger', ttl: UPLOAD_REFUSAL_TTL_MS },
        );
      } else {
        pushToast(items.length === 1 ? `Uploaded ${items[0].file.name}` : `Uploaded ${r.done} files`, {
          kind: 'success',
        });
      }
      reload();
      void refreshMetrics();
    } finally {
      setBusy(false);
      setUploadProg(null);
    }
  }

  async function onUpload(e: Event) {
    const input = e.target as HTMLInputElement;
    const files = Array.from(input.files ?? []);
    input.value = '';
    await runBatch(files.map((file) => ({ file, destPath: dir })));
  }

  /** Folder upload: each picked file carries webkitRelativePath
   *  ("folder/sub/file.txt") — recreate that tree under the current dir. */
  async function onUploadFolder(e: Event) {
    const input = e.target as HTMLInputElement;
    const files = Array.from(input.files ?? []);
    input.value = '';
    await runBatch(
      files.map((file) => {
        const relPath = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
        const sub = relPath.split('/').slice(0, -1).join('/');
        return { file, destPath: [dir, sub].filter(Boolean).join('/') };
      }),
    );
  }

  /** Zip upload: the server unpacks the archive into the current dir; the
   *  .zip itself is not kept. */
  async function onUploadZip(e: Event) {
    const input = e.target as HTMLInputElement;
    const files = Array.from(input.files ?? []);
    input.value = '';
    if (!files.length) return;
    setBusy(true);
    try {
      let extracted = 0;
      for (const file of files) {
        const r = await uploadZip(file, dir);
        extracted += r.extracted;
      }
      pushToast(`Extracted ${extracted} file${extracted === 1 ? '' : 's'}`, { kind: 'success' });
      reload();
      void refreshMetrics();
    } catch (err) {
      pushUploadError(err, 'Extract failed');
    } finally {
      setBusy(false);
    }
  }

  /** Create a folder (and any missing parents) and show the result. Used by
   *  "+ Folder" and by the missing-path notice's "Create folder". */
  async function createFolder(path: string, label: string) {
    setBusy(true);
    try {
      await makeDirectory(path);
      pushToast(`Created ${label}/`, { kind: 'success' });
      reload();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'mkdir failed', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  function onMkdirConfirm(name: string) {
    setMkdirOpen(false);
    if (name) void createFolder(rel(name), name);
  }

  async function onRenameConfirm(newName: string) {
    const target = renameTarget;
    setRenameTarget(null);
    if (!target || !newName || newName === target.name) return;
    const from = rel(target.name);
    const to = rel(newName);
    setBusy(true);
    try {
      await renameFile(from, to);
      pushToast(`Renamed to ${newName}`, { kind: 'success' });
      if (selected === from) closePreview();
      reload();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Rename failed', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  async function onDeleteConfirm() {
    const target = deleteTarget;
    setDeleteTarget(null);
    if (!target) return;
    const p = rel(target.name);
    setBusy(true);
    try {
      await deleteFile(p);
      pushToast(`Deleted ${target.name}`, { kind: 'success' });
      if (selected === p) closePreview();
      reload();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Delete failed', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  // A value starting with '/' is a path being typed for a jump, not a filter.
  const query = filter.trim().startsWith('/') ? '' : filter.trim().toLowerCase();
  const visible = query ? state.entries.filter((e) => e.name.toLowerCase().includes(query)) : state.entries;
  const dirs = visible.filter((e) => e.kind === 'dir').sort((a, b) => a.name.localeCompare(b.name));
  const files = visible.filter((e) => e.kind === 'file').sort((a, b) => a.name.localeCompare(b.name));
  const showSkeleton = state.status === 'loading' && state.entries.length === 0;
  const showEmpty = state.status === 'ready' && visible.length === 0;

  return (
    <div class="route route-files">
      <header class="route-header route-header-with-action">
        <div>
          <h1 class="route-title">Files</h1>
          <p class="route-subtitle muted">
            Browse /home/dev. Click a file to preview; a directory to enter.
          </p>
        </div>
        <MutatorOnly>
          <div class="files-actions">
            {uploadProg && (
              <span class="files-upload-prog muted mono" role="status">
                Uploading {uploadProg.done}/{uploadProg.total}…
              </span>
            )}
            <Button variant="ghost" onClick={() => setMkdirOpen(true)} disabled={busy}>
              <Icon name="plus" size={14} /> Folder
            </Button>
            <label class="files-upload" title="Upload a .zip and extract it here (the archive itself is not kept)">
              <input type="file" accept=".zip" multiple onChange={onUploadZip} hidden />
              <span class="btn btn-ghost btn-md">
                <Icon name="inbox" size={14} /> Unzip
              </span>
            </label>
            <label class="files-upload" title="Upload a whole folder (subdirectories are preserved)">
              {/* webkitdirectory isn't in the JSX typings but is universally
                  supported for directory pickers (Chrome/Firefox/Safari). */}
              <input type="file" onChange={onUploadFolder} hidden {...({ webkitdirectory: true } as Record<string, unknown>)} />
              <span class="btn btn-secondary btn-md">
                <Icon name="plus" size={14} /> Upload folder
              </span>
            </label>
            <label class="files-upload">
              <input type="file" multiple onChange={onUpload} hidden />
              <span class="btn btn-secondary btn-md">
                <Icon name="plus" size={14} /> Upload
              </span>
            </label>
          </div>
        </MutatorOnly>
      </header>

      <nav class="files-crumbs mono">
        <button class="files-crumb" onClick={() => openDir('')}>{WORKSPACE_HOME}</button>
        {dir.split('/').filter(Boolean).map((p, i, arr) => {
          const upTo = arr.slice(0, i + 1).join('/');
          return (
            <span key={upTo}>
              <span class="files-crumb-sep">/</span>
              <button class="files-crumb" onClick={() => openDir(upTo)}>{p}</button>
            </span>
          );
        })}
      </nav>

      <PathFilter value={filter} onChange={setFilter} onJump={openDir} />

      <FindNotice state={find} onOpen={openDir} onDismiss={() => navigate(filesLocation(dir), true)} />
      {state.error && <LoadErrorNotice error={state.error} onRetry={reload} onHome={() => openDir('')} />}
      {state.slow && state.status === 'loading' && <SlowNotice onRetry={reload} />}
      {/* Notices stay up while the next load runs, like the table does. */}
      {!state.error && state.missing && (
        <MissingNotice
          missing={state.missing}
          dir={dir}
          busy={busy}
          onCreateFolder={(path, label) => void createFolder(path, label)}
        />
      )}
      {!state.error && <HiddenNotice dir={dir} hiddenCount={state.hiddenCount} />}

      <UploadUsageNote />

      <div class={`files-body${selected ? ' files-body-split' : ''}`}>
        <div class="files-table-wrap">
          <table class="files-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Size</th>
                <th>Modified</th>
                <th class="files-actions-head"></th>
              </tr>
            </thead>
            <tbody>
              {dir && (
                <tr class="files-row files-row-up">
                  <td colSpan={4}>
                    <button class="files-row-btn" onClick={goUp}>
                      <Icon name="chevron-right" size={14} class="files-up-icon" />
                      <span>..</span>
                    </button>
                  </td>
                </tr>
              )}
              {dirs.map((e) => (
                <tr class="files-row" key={`d:${e.name}`}>
                  <td>
                    <button class="files-row-btn" onClick={() => go(e.name, e.kind)}>
                      <Icon name="files" size={14} />
                      <span>{e.name}/</span>
                    </button>
                  </td>
                  <td class="muted mono">—</td>
                  <td class="muted mono">{new Date(e.mtime * 1000).toLocaleDateString()}</td>
                  <td>
                    <RowActions
                      entry={e}
                      path={rel(e.name)}
                      onRename={() => setRenameTarget(e)}
                      onDelete={() => setDeleteTarget(e)}
                    />
                  </td>
                </tr>
              ))}
              {files.map((e) => {
                const p = rel(e.name);
                const isSelected = selected === p;
                return (
                  <tr
                    class={`files-row${isSelected ? ' files-row-selected' : ''}`}
                    key={`f:${e.name}`}
                    ref={isSelected ? selectedRow : undefined}
                  >
                    <td>
                      <button class="files-row-btn" onClick={() => selectFile(p)}>
                        <Icon name="inbox" size={14} />
                        <span>{e.name}</span>
                      </button>
                    </td>
                    <td class="muted mono">{formatBytes(e.size)}</td>
                    <td class="muted mono">{new Date(e.mtime * 1000).toLocaleDateString()}</td>
                    <td>
                      <RowActions
                        entry={e}
                        path={p}
                        onDownload={() => onDownload(e.name)}
                        onRename={() => setRenameTarget(e)}
                        onDelete={() => setDeleteTarget(e)}
                      />
                    </td>
                  </tr>
                );
              })}
              {showEmpty && (
                <tr class="files-row files-row-empty">
                  <td colSpan={4} class="muted">
                    {query ? (
                      <>
                        No items match “{filter.trim()}”.{' '}
                        <button class="files-notice-link" onClick={() => setFilter('')}>Clear filter</button>
                      </>
                    ) : (
                      'This folder is empty.'
                    )}
                  </td>
                </tr>
              )}
              {showSkeleton && (
                <>
                  {Array.from({ length: 5 }, (_, i) => (
                    <tr class="files-row files-row-skeleton" key={`skeleton-${i}`} aria-hidden="true">
                      <td><span class="files-skeleton-cell files-skeleton-name" /></td>
                      <td><span class="files-skeleton-cell files-skeleton-size" /></td>
                      <td><span class="files-skeleton-cell files-skeleton-date" /></td>
                      <td />
                    </tr>
                  ))}
                </>
              )}
            </tbody>
          </table>
        </div>

        {selected && (
          <PreviewPane
            path={selected}
            name={selected.split('/').pop() || selected}
            preview={preview}
            busy={previewBusy}
            error={previewErr}
            onClose={closePreview}
            onDownload={() => onDownload(baseName(selected))}
          />
        )}
      </div>

      <PromptDialog
        open={mkdirOpen}
        title="New folder"
        body={dir ? `Create under ${dir}` : `Create under ${WORKSPACE_HOME}`}
        placeholder="folder-name"
        confirmLabel="Create"
        onConfirm={onMkdirConfirm}
        onCancel={() => setMkdirOpen(false)}
      />

      <PromptDialog
        open={renameTarget !== null}
        title="Rename"
        body={renameTarget ? `Rename ${renameTarget.name}` : ''}
        initial={renameTarget?.name ?? ''}
        placeholder="new-name"
        confirmLabel="Rename"
        onConfirm={onRenameConfirm}
        onCancel={() => setRenameTarget(null)}
      />

      <ConfirmDialog
        open={deleteTarget !== null}
        title={`Delete ${deleteTarget?.name ?? ''}?`}
        body={
          deleteTarget?.kind === 'dir'
            ? 'The folder must be empty. This cannot be undone.'
            : 'This permanently removes the file. This cannot be undone.'
        }
        confirmLabel="Delete"
        destructive
        onConfirm={onDeleteConfirm}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}

/** Per-row action cluster. Download only shows for files (dirs can't stream);
 *  Rename + Delete are mutations, gated by MutatorOnly. VS Code link stays. */
function RowActions({
  entry,
  path,
  onDownload,
  onRename,
  onDelete,
}: {
  entry: FileEntry;
  path: string;
  onDownload?: () => void;
  onRename: () => void;
  onDelete: () => void;
}) {
  return (
    <div class="files-row-actions">
      {onDownload && (
        <button
          class="files-icon-btn"
          title={`Download ${entry.name}`}
          aria-label={`Download ${entry.name}`}
          onClick={(e) => { e.stopPropagation(); onDownload(); }}
        >
          <Icon name="download" size={13} />
        </button>
      )}
      <MutatorOnly>
        <button
          class="files-icon-btn"
          title={`Rename ${entry.name}`}
          aria-label={`Rename ${entry.name}`}
          onClick={(e) => { e.stopPropagation(); onRename(); }}
        >
          <Icon name="pencil" size={13} />
        </button>
        <button
          class="files-icon-btn files-icon-btn-danger"
          title={`Delete ${entry.name}`}
          aria-label={`Delete ${entry.name}`}
          onClick={(e) => { e.stopPropagation(); onDelete(); }}
        >
          <Icon name="trash" size={13} />
        </button>
      </MutatorOnly>
      <OpenInVscode path={path} kind={entry.kind} />
    </div>
  );
}

/** Right-hand preview pane. Renders text inline (mono, scrollable), images/
 *  video via the raw media endpoint, and a download fallback for binary or
 *  undecodable content. */
function PreviewPane({
  path,
  name,
  preview,
  busy,
  error,
  onClose,
  onDownload,
}: {
  path: string;
  name: string;
  preview: FilePreview | null;
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onDownload: () => void;
}) {
  return (
    <aside class="files-preview" aria-label={`Preview of ${name}`}>
      <header class="files-preview-head">
        <span class="files-preview-name mono" title={path}>{name}</span>
        <div class="files-preview-head-actions">
          <button class="files-icon-btn" title="Download" aria-label="Download" onClick={onDownload}>
            <Icon name="download" size={14} />
          </button>
          <button class="files-icon-btn" title="Close preview" aria-label="Close preview" onClick={onClose}>
            <Icon name="close" size={14} />
          </button>
        </div>
      </header>

      <div class="files-preview-body">
        {busy && <p class="muted files-preview-msg">Loading preview…</p>}
        {!busy && error && <p class="trig-error files-preview-msg">{error}</p>}
        {!busy && !error && preview && (
          <>
            {preview.kind === 'text' && (
              <>
                {preview.truncated && (
                  <p class="files-preview-trunc muted">
                    Showing the first {formatBytes(preview.content.length)} of {formatBytes(preview.size)} — download for the full file.
                  </p>
                )}
                <pre class="files-preview-text mono">{preview.content}</pre>
              </>
            )}
            {preview.kind === 'image' && (
              <img class="files-preview-img" src={fileRawUrl(preview.path)} alt={name} />
            )}
            {preview.kind === 'video' && (
              <video class="files-preview-video" src={fileRawUrl(preview.path)} controls />
            )}
            {preview.kind === 'binary' && (
              <div class="files-preview-binary">
                <Icon name="inbox" size={28} />
                <p class="muted">
                  {preview.reason === 'too_large' ? 'File is too large to preview.' : 'Binary file — no inline preview.'}
                </p>
                <p class="muted mono">{formatBytes(preview.size)}</p>
                <Button variant="secondary" onClick={onDownload}>
                  <Icon name="download" size={14} /> Download
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}

/** Per-row "Open in VS Code" affordance. Files open at their parent
 *  folder (code-server's URL-payload `openFile` syntax varies between
 *  versions, but `?folder=<parent>` is universal and the file tree
 *  highlights the requested file via the path navigation). Directories
 *  open as the workspace folder. Hidden in read-only public demo via
 *  the MutatorOnly wrapper at the call sites — code-server is unauth'd
 *  there too so we don't surface a link that opens an editor session. */
function OpenInVscode({ path, kind }: { path: string; kind: 'dir' | 'file' }) {
  const absHome = '/home/dev';
  const abs = `${absHome}/${path}`;
  const folder = kind === 'dir'
    ? abs
    : abs.slice(0, abs.lastIndexOf('/')) || absHome;
  const href = vscodeUrl(folder);
  return (
    <a
      class="files-row-vscode"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={kind === 'dir' ? 'Open folder in VS Code' : 'Open parent folder in VS Code'}
      aria-label={kind === 'dir' ? `Open ${path} in VS Code` : `Open parent of ${path} in VS Code`}
      onClick={(e) => e.stopPropagation()}
    >
      <Icon name="link" size={12} />
    </a>
  );
}
