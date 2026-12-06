import { describe, expect, it } from 'vitest';
import { readTextPreview, TEXT_PREVIEW_MAX_LINES } from './textPreview';

const lines = (n: number) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join('\n');

describe('readTextPreview', () => {
  it('returns a small file whole, with no notice', async () => {
    const r = await readTextPreview(new Blob(['a\nb\nc\n']));
    expect(r).toEqual({ text: 'a\nb\nc', notice: null, binary: false });
  });

  it('caps at 2,000 lines and says how many there are', async () => {
    const r = await readTextPreview(new Blob([lines(2500)]));
    expect(r.text.split('\n')).toHaveLength(TEXT_PREVIEW_MAX_LINES);
    expect(r.text.endsWith('line 2000')).toBe(true);
    expect(r.notice).toMatch(/^Showing first 2,?000 lines of 2,?500$/);
  });

  it('caps by size, stopping at a whole line', async () => {
    const r = await readTextPreview(new Blob([lines(100)]), { maxBytes: 64 });
    expect(r.text.length).toBeLessThanOrEqual(64);
    expect(r.text.split('\n').every((l) => /^line \d+$/.test(l))).toBe(true);
    expect(r.notice).toMatch(/^Showing first \d+ lines of 100$/);
  });

  it('reads only the start of a file too big to read whole', async () => {
    const big = new Blob(['x'.repeat(40) + '\n' + 'y'.repeat(9 * 1024 * 1024)]);
    const r = await readTextPreview(big, { maxBytes: 100 });
    // The partial last line is dropped; the notice gives sizes instead of a line total.
    expect(r.text).toBe('x'.repeat(40));
    expect(r.notice).toBe('Showing first 1 line (first 100 B of 9.0 MB)');
  });

  it('shows the start of one enormous line rather than nothing', async () => {
    const r = await readTextPreview(new Blob(['z'.repeat(500)]), { maxBytes: 100 });
    expect(r.text).toBe('z'.repeat(100));
    expect(r.notice).toBe('Showing the first 100 B of 500 B');
  });

  it('flags NUL bytes as binary', async () => {
    const r = await readTextPreview(new Blob([new Uint8Array([0x50, 0x4b, 0x00, 0x03])]));
    expect(r.binary).toBe(true);
  });

  it('keeps markup as literal text', async () => {
    const r = await readTextPreview(new Blob(['<script>alert(1)</script>']));
    expect(r.text).toBe('<script>alert(1)</script>');
  });
});
