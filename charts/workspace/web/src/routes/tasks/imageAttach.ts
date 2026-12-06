import { uploadFile, uploadZip } from '../../api/files';

/**
 * Image-paste support for the Send-message composer (issue #179).
 *
 * The composer's follow-up path is text-only: prompts reach Claude Code via
 * `tmux paste-buffer`, which can't carry binary image bytes. But Claude Code
 * reads image files referenced by absolute path in the prompt text. So a
 * pasted/dropped image is uploaded to the task's own attachments dir (reusing
 * the existing /api/files/upload endpoint) and its saved absolute path is
 * injected into the outgoing prompt.
 */

// Claude Code keys an image's MIME type off the file EXTENSION, not magic
// bytes (anthropics/claude-code#35866) — so we must save with an extension
// that matches the blob's real type or the read tool 400s. Map the common
// browser image MIME types; anything unknown falls back to .png.
const MIME_EXT: Record<string, string> = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/jpg': 'jpg',
  'image/webp': 'webp',
  'image/gif': 'gif',
  'image/bmp': 'bmp',
  'image/svg+xml': 'svg',
  'image/avif': 'avif',
  'image/heic': 'heic',
  'image/heif': 'heif',
  'image/tiff': 'tiff',
};

export function extForImageMime(mime: string): string {
  return MIME_EXT[(mime || '').toLowerCase()] ?? 'png';
}

export function isImageFile(f: File | null | undefined): f is File {
  return !!f && typeof f.type === 'string' && f.type.startsWith('image/');
}

// ── Non-image attachments (issue #293) ─────────────────────────────────────
// The Hypervisor chat can attach any file Claude Code can actually *read* by
// path (docs, text, source code, images). Everything is path-based: the file
// is uploaded to disk and its absolute path is appended to the prompt, so the
// on-disk EXTENSION is what Claude keys the file type off — see MIME_EXT note.
//
// Video is deliberately excluded: Claude can't read video, so silently
// appending a video path would be a lie. The UI rejects it with a message.

/** Extensions we allow attaching (lower-case, no dot). Images + text/docs +
 *  common source-code files — all things the model can read by path today. */
const ALLOWED_EXTS = new Set<string>([
  // images (as before)
  'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'avif', 'heic', 'heif', 'tiff',
  // docs / structured text
  'txt', 'md', 'markdown', 'pdf', 'csv', 'tsv', 'json', 'jsonl', 'log', 'yaml', 'yml',
  'html', 'htm', 'xml', 'toml', 'ini', 'env', 'conf',
  // source code
  'js', 'jsx', 'mjs', 'cjs', 'ts', 'tsx', 'py', 'go', 'rs', 'java', 'kt', 'kts',
  'c', 'h', 'cpp', 'cc', 'hpp', 'cxx', 'cs', 'rb', 'php', 'swift', 'scala', 'sh',
  'bash', 'zsh', 'sql', 'css', 'scss', 'sass', 'less', 'r', 'lua', 'pl', 'dart',
  'vue', 'svelte', 'proto', 'gradle', 'tf',
  // archives — uploaded with server-side extraction (issue #356): the agent
  // gets the unpacked folder's path, not the (unreadable) zip bytes.
  'zip',
]);

/** The extensions above joined for an <input accept> attribute, plus image/*
 *  so mobile pickers still surface the camera/photos shortcuts. */
export const ATTACH_ACCEPT = ['image/*', ...[...ALLOWED_EXTS].map((e) => `.${e}`)].join(',');

/** Pull the lower-cased extension (no dot) from a filename, or '' if none. */
function extOf(name: string): string {
  const dot = name.lastIndexOf('.');
  if (dot <= 0 || dot === name.length - 1) return '';
  return name.slice(dot + 1).toLowerCase();
}

export function isVideoFile(f: File | null | undefined): f is File {
  return !!f && typeof f.type === 'string' && f.type.startsWith('video/');
}

/**
 * Whether a file may be attached to a Hypervisor message. Decided primarily by
 * the filename EXTENSION (that's what Claude Code reads), with a MIME fallback
 * for files that arrive without a useful extension (e.g. clipboard blobs).
 * Video is always rejected — the model can't read it.
 */
export function isAllowedFile(f: File | null | undefined): f is File {
  if (!f) return false;
  const type = (f.type || '').toLowerCase();
  if (type.startsWith('video/')) return false;
  const ext = extOf(f.name || '');
  if (ext) return ALLOWED_EXTS.has(ext);
  // No extension — fall back to MIME for the readable-by-path types.
  if (type.startsWith('image/')) return true;
  if (type.startsWith('text/')) return true;
  return type === 'application/json' || type === 'application/pdf';
}

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'avif', 'heic', 'heif', 'tiff']);
/** Everything the attach flow accepts that is text on disk: the docs and
 *  source-code extensions above (svg is XML), i.e. all but raster images,
 *  pdf and zip. */
const TEXT_EXTS = new Set([...ALLOWED_EXTS].filter((e) => !IMAGE_EXTS.has(e) && e !== 'pdf' && e !== 'zip'));
const TEXT_MIMES = new Set([
  'application/json', 'application/x-ndjson', 'application/xml', 'application/javascript',
  'application/x-yaml', 'application/yaml', 'application/toml', 'application/x-sh', 'application/sql',
]);

/**
 * How the composer lightbox can show a non-image attachment: its text read
 * client-side, a PDF rendered from a blob URL, or neither (zip, an image the
 * browser didn't type as one, anything unknown) — which gets an info card.
 */
export function docPreviewKind(f: { name?: string; type?: string }): 'text' | 'pdf' | 'none' {
  const ext = extOf(f.name || '');
  const type = (f.type || '').toLowerCase();
  if (ext === 'pdf' || type === 'application/pdf') return 'pdf';
  if (ext) return TEXT_EXTS.has(ext) ? 'text' : 'none';
  if (type.startsWith('text/') || TEXT_MIMES.has(type)) return 'text';
  return 'none';
}

/**
 * Resolve the on-disk extension for an uploaded file. PREFERS the original
 * filename's extension (a .pdf must stay .pdf or Claude reads it wrong), and
 * only falls back to the MIME map — and finally 'png' — for extension-less
 * blobs, which in practice are always pasted images.
 */
export function extForFile(f: File): string {
  const ext = extOf(f.name || '');
  if (ext) return ext;
  return MIME_EXT[(f.type || '').toLowerCase()] ?? 'png';
}

/** Pull image files out of a paste's clipboard items. */
export function imagesFromClipboard(data: DataTransfer | null): File[] {
  if (!data) return [];
  const out: File[] = [];
  for (const item of Array.from(data.items)) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const f = item.getAsFile();
      if (f) out.push(f);
    }
  }
  return out;
}

/** Pull ALL file items (any type) out of a paste's clipboard items. The
 *  caller filters with isAllowedFile so rejected types still get feedback. */
export function filesFromClipboard(data: DataTransfer | null): File[] {
  if (!data) return [];
  const out: File[] = [];
  for (const item of Array.from(data.items)) {
    if (item.kind === 'file') {
      const f = item.getAsFile();
      if (f) out.push(f);
    }
  }
  return out;
}

/**
 * Read text AND images from the async clipboard for the toolbar "Paste" button
 * (which, unlike a textarea paste event, has no ClipboardEvent to inspect).
 * Uses navigator.clipboard.read() where available — that's the only API that
 * exposes image blobs — and falls back to readText() when it's missing or the
 * read is blocked, so behaviour degrades to the old text-only path rather than
 * throwing. Images are wrapped as Files with a MIME-correct extension so the
 * downstream upload names them the same way a direct paste/drop does.
 */
export async function readClipboard(): Promise<{ text: string; images: File[] }> {
  const images: File[] = [];
  let text = '';
  const clip = navigator.clipboard as (Clipboard & { read?: () => Promise<ClipboardItem[]> }) | undefined;
  if (clip?.read) {
    try {
      const items = await clip.read();
      for (const item of items) {
        const imgType = item.types.find((t) => t.startsWith('image/'));
        if (imgType) {
          const blob = await item.getType(imgType);
          images.push(new File([blob], `pasted.${extForImageMime(blob.type)}`, { type: blob.type }));
        } else if (item.types.includes('text/plain')) {
          text += await (await item.getType('text/plain')).text();
        }
      }
      return { text, images };
    } catch {
      /* fall through to readText — read() can throw on permission / focus */
    }
  }
  try {
    text = (await clip?.readText?.()) ?? '';
  } catch {
    /* clipboard unavailable — caller treats empty text + no images as a no-op */
  }
  return { text, images };
}

let _seq = 0;
/**
 * Upload a pasted/dropped/picked file into the task's attachments dir and
 * return the absolute on-disk path Claude Code will read. The saved filename
 * keeps a correct extension (the original's when present, else derived from
 * the MIME type — see MIME_EXT note above) so the read tool classifies it
 * right: a .pdf stays a .pdf, a .txt stays a .txt.
 */
export async function uploadTaskFile(taskId: string, file: File): Promise<string> {
  const ext = extForFile(file);
  const stamp = `${Date.now().toString(36)}-${(_seq++).toString(36)}`;
  const destPath = `.claude-tasks/${taskId}/attachments`;
  // Zips are extracted server-side into their own subfolder (issue #356) —
  // Claude can't read archive bytes, but it can explore the unpacked tree, so
  // the path injected into the prompt is the FOLDER, not the .zip.
  if (ext === 'zip') {
    const base = (file.name || 'archive').replace(/\.zip$/i, '').replace(/[^\w.-]+/g, '_') || 'archive';
    const res = await uploadZip(file, `${destPath}/${base}-${stamp}`, `${base}.zip`);
    return res.absolute_path;
  }
  const name = `pasted-${stamp}.${ext}`;
  const res = await uploadFile(file, destPath, name);
  return res.absolute_path;
}

/** Back-compat alias — the Build-tab composer still imports uploadTaskImage.
 *  Images resolve their extension the same way, so behaviour is unchanged. */
export const uploadTaskImage = uploadTaskFile;

// ── Duplicate guard ─────────────────────────────────────────────────────────
// Pasting the same screenshot twice is an easy slip — a 56px thumbnail gives
// no hint it is already there — and each copy costs the agent another image
// read. A file is a duplicate when its bytes match an attachment already in
// the composer (or an earlier file in the same paste/drop), regardless of name:
// a re-pasted clipboard image arrives as a fresh `image.png` every time.

const digestCache = new WeakMap<Blob, Promise<string | null>>();

/**
 * SHA-256 of a blob's bytes as lower-case hex, memoised per Blob so a file
 * already in the composer is hashed at most once however many pastes it is
 * compared against. Resolves null where Web Crypto is unavailable (plain-HTTP
 * origins have no `crypto.subtle`) or the read fails: the guard then fails
 * open, which is exactly the behaviour before it existed.
 */
export function fileDigest(blob: Blob): Promise<string | null> {
  let p = digestCache.get(blob);
  if (!p) {
    p = (async () => {
      const subtle = globalThis.crypto?.subtle;
      if (!subtle) return null;
      try {
        const buf = await subtle.digest('SHA-256', await blob.arrayBuffer());
        return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
      } catch {
        return null;
      }
    })();
    digestCache.set(blob, p);
  }
  return p;
}

export interface DuplicateHandlers {
  /** Files to attach. Called synchronously for every file whose size matches
   *  nothing (no hashing needed), and later for files that survived hashing. */
  accept: (files: File[]) => void;
  /** One call per file whose bytes match something already attached. */
  duplicate: (file: File) => void;
}

/**
 * Drop byte-identical files before they become attachment chips. Two files
 * can only be identical if their sizes match, so that is checked first and
 * synchronously: the common case (a new screenshot) is accepted in the same
 * tick, keeping paste → chip → Enter as immediate as before, and only a size
 * collision pays for a SHA-256. `existing` is the composer's current files;
 * entries without a File (none today) are simply never matched.
 */
export function screenDuplicates(
  incoming: File[],
  existing: Array<Blob | undefined>,
  { accept, duplicate }: DuplicateHandlers,
): void {
  const have = existing.filter((b): b is Blob => !!b);
  const sizeCount = new Map<number, number>();
  for (const f of [...have, ...incoming]) sizeCount.set(f.size, (sizeCount.get(f.size) ?? 0) + 1);
  const unique = incoming.filter((f) => sizeCount.get(f.size) === 1);
  const suspects = incoming.filter((f) => sizeCount.get(f.size)! > 1);
  if (unique.length) accept(unique);
  if (!suspects.length) return;
  void (async () => {
    const sizes = new Set(suspects.map((f) => f.size));
    const seen = new Set<string>();
    for (const b of have) {
      if (!sizes.has(b.size)) continue;
      const d = await fileDigest(b);
      if (d) seen.add(`${b.size}:${d}`);
    }
    const fresh: File[] = [];
    for (const f of suspects) {
      const d = await fileDigest(f);
      const key = d && `${f.size}:${d}`;
      if (key && seen.has(key)) {
        duplicate(f);
        continue;
      }
      if (key) seen.add(key);
      fresh.push(f);
    }
    if (fresh.length) accept(fresh);
  })();
}
