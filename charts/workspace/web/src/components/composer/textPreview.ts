import { formatBytes } from '../../util/formatBytes';

/**
 * Client-side reading for the attachment lightbox's document slides. Nothing
 * here touches the network: the bytes come from the File the user picked,
 * pasted or dropped, which the composer still holds until the message is sent.
 */

/** How the lightbox shows a non-image attachment. */
export type DocPreviewKind = 'text' | 'pdf' | 'none';

/** Cap on what a text slide reads and renders: a 50 MB log must not freeze
 *  the tab just because someone clicked its pill. */
export const TEXT_PREVIEW_MAX_BYTES = 200 * 1024;
export const TEXT_PREVIEW_MAX_LINES = 2000;
/** Up to this size the whole file is read so the notice can say "of M lines";
 *  beyond it only the first TEXT_PREVIEW_MAX_BYTES are read. */
const COUNT_LINES_MAX_BYTES = 8 * 1024 * 1024;

export interface TextPreview {
  /** What to render, as plain text. */
  text: string;
  /** "Showing first N lines of M" (or of a byte count) when cut short; else null. */
  notice: string | null;
  /** A NUL byte in what was read: the file isn't text whatever its name says. */
  binary: boolean;
}

function readBlobText(blob: Blob): Promise<string> {
  if (typeof blob.text === 'function') return blob.text();
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result ?? ''));
    r.onerror = () => reject(r.error);
    r.readAsText(blob);
  });
}

/** Split into lines, without a phantom empty line after a trailing newline. */
function splitLines(s: string): string[] {
  const lines = s.split(/\r\n|\n|\r/);
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop();
  return lines;
}

/**
 * Read the start of a text attachment for display. Shows at most
 * `maxLines` lines and about `maxBytes` characters, and says how much was
 * left out. A file small enough to read whole reports its true line count;
 * a bigger one is read only up to the cap and the notice gives sizes instead.
 */
export async function readTextPreview(
  blob: Blob,
  { maxBytes = TEXT_PREVIEW_MAX_BYTES, maxLines = TEXT_PREVIEW_MAX_LINES } = {},
): Promise<TextPreview> {
  const whole = blob.size <= Math.max(COUNT_LINES_MAX_BYTES, maxBytes);
  const raw = await readBlobText(whole ? blob : blob.slice(0, maxBytes));
  if (raw.includes('\u0000')) return { text: '', notice: null, binary: true };

  const all = splitLines(raw);
  // A partial read ends mid-line; drop that fragment unless it is all we have.
  if (!whole && all.length > 1) all.pop();

  const shown: string[] = [];
  let chars = 0;
  let cutMidLine = false;
  for (const line of all) {
    if (shown.length >= maxLines) break;
    if (chars + line.length > maxBytes) {
      // One enormous line (minified JSON): show its start rather than nothing.
      if (!shown.length) {
        shown.push(line.slice(0, maxBytes));
        cutMidLine = true;
      }
      break;
    }
    shown.push(line);
    chars += line.length + 1;
  }

  const text = shown.join('\n');
  const n = shown.length.toLocaleString();
  const linesWord = shown.length === 1 ? 'line' : 'lines';
  let notice: string | null = null;
  if (whole && shown.length < all.length) {
    notice = `Showing first ${n} ${linesWord} of ${all.length.toLocaleString()}`;
  } else if (!whole) {
    notice = `Showing first ${n} ${linesWord} (first ${formatBytes(maxBytes)} of ${formatBytes(blob.size)})`;
  } else if (cutMidLine) {
    notice = `Showing the first ${formatBytes(maxBytes)} of ${formatBytes(blob.size)}`;
  }
  return { text, notice, binary: false };
}
