import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest';

vi.mock('../../api/files', () => ({
  uploadFile: vi.fn(async () => ({ ok: true, path: 'x', absolute_path: '/home/dev/x/pasted.txt', size: 1 })),
  uploadZip: vi.fn(async () => ({ ok: true, path: 'x', absolute_path: '/home/dev/x/extracted-dir', extracted: 3 })),
}));

import { uploadFile, uploadZip } from '../../api/files';
import {
  extForImageMime,
  extForFile,
  isImageFile,
  isAllowedFile,
  isVideoFile,
  imagesFromClipboard,
  filesFromClipboard,
  readClipboard,
  uploadTaskFile,
  fileDigest,
  screenDuplicates,
  docPreviewKind,
  ATTACH_ACCEPT,
} from './imageAttach';

const file = (name: string, type = '') => new File([''], name, { type });

describe('extForImageMime', () => {
  it('maps common image MIME types to their extension', () => {
    expect(extForImageMime('image/png')).toBe('png');
    expect(extForImageMime('image/jpeg')).toBe('jpg');
    expect(extForImageMime('image/webp')).toBe('webp');
    expect(extForImageMime('image/gif')).toBe('gif');
    expect(extForImageMime('image/svg+xml')).toBe('svg');
  });

  it('is case-insensitive', () => {
    expect(extForImageMime('IMAGE/PNG')).toBe('png');
  });

  it('falls back to png for unknown / empty types', () => {
    expect(extForImageMime('')).toBe('png');
    expect(extForImageMime('application/octet-stream')).toBe('png');
  });
});

describe('isImageFile', () => {
  it('accepts image/* files and rejects everything else', () => {
    expect(isImageFile(new File([''], 'a.png', { type: 'image/png' }))).toBe(true);
    expect(isImageFile(new File([''], 'a.txt', { type: 'text/plain' }))).toBe(false);
    expect(isImageFile(null)).toBe(false);
    expect(isImageFile(undefined)).toBe(false);
  });
});

describe('isVideoFile', () => {
  it('accepts video/* and rejects the rest', () => {
    expect(isVideoFile(file('clip.mp4', 'video/mp4'))).toBe(true);
    expect(isVideoFile(file('a.png', 'image/png'))).toBe(false);
    expect(isVideoFile(null)).toBe(false);
  });
});

describe('isAllowedFile', () => {
  it('accepts docs / text / structured files by extension', () => {
    for (const n of ['notes.txt', 'README.md', 'doc.markdown', 'report.pdf', 'data.csv', 'x.json', 'app.log', 'k8s.yaml', 'c.yml', 'page.html', 'feed.xml']) {
      expect(isAllowedFile(file(n))).toBe(true);
    }
  });

  it('accepts common source-code files', () => {
    for (const n of ['a.ts', 'b.tsx', 'c.js', 'main.py', 'srv.go', 'lib.rs', 'App.java', 'q.sql', 'style.css']) {
      expect(isAllowedFile(file(n))).toBe(true);
    }
  });

  it('accepts images (extension or MIME)', () => {
    expect(isAllowedFile(file('a.png', 'image/png'))).toBe(true);
    expect(isAllowedFile(file('pasted', 'image/jpeg'))).toBe(true); // no extension, MIME wins
  });

  it('rejects video with any extension or MIME', () => {
    expect(isAllowedFile(file('movie.mp4', 'video/mp4'))).toBe(false);
    expect(isAllowedFile(file('movie.mov'))).toBe(false);
    expect(isAllowedFile(file('novideoext', 'video/webm'))).toBe(false);
  });

  it('accepts zip archives (extracted server-side, #356)', () => {
    expect(isAllowedFile(file('archive.zip', 'application/zip'))).toBe(true);
    expect(isAllowedFile(file('SNAPSHOT.ZIP'))).toBe(true);
  });

  it('rejects unsupported binary types', () => {
    expect(isAllowedFile(file('a.exe', 'application/octet-stream'))).toBe(false);
    expect(isAllowedFile(file('installer.dmg'))).toBe(false);
    expect(isAllowedFile(file('noext'))).toBe(false);
    expect(isAllowedFile(null)).toBe(false);
    expect(isAllowedFile(undefined)).toBe(false);
  });
});

describe('extForFile', () => {
  it('prefers the original filename extension (kept lower-case)', () => {
    expect(extForFile(file('report.pdf', 'application/pdf'))).toBe('pdf');
    expect(extForFile(file('NOTES.MD', 'text/markdown'))).toBe('md');
    expect(extForFile(file('a.txt', 'text/plain'))).toBe('txt');
    expect(extForFile(file('Component.tsx'))).toBe('tsx');
  });

  it('keeps the real extension even when the MIME would map elsewhere', () => {
    // A .pdf must never be rewritten to .png just because MIME is unknown.
    expect(extForFile(file('doc.pdf', 'application/octet-stream'))).toBe('pdf');
  });

  it('falls back to the MIME map for extension-less blobs', () => {
    expect(extForFile(file('pasted', 'image/png'))).toBe('png');
    expect(extForFile(file('pasted', 'image/jpeg'))).toBe('jpg');
  });

  it('falls back to png only for extension-less unknown blobs', () => {
    expect(extForFile(file('pasted', ''))).toBe('png');
  });
});

describe('ATTACH_ACCEPT', () => {
  it('includes image/* and representative document/code extensions', () => {
    expect(ATTACH_ACCEPT).toContain('image/*');
    expect(ATTACH_ACCEPT).toContain('.pdf');
    expect(ATTACH_ACCEPT).toContain('.md');
    expect(ATTACH_ACCEPT).toContain('.tsx');
    expect(ATTACH_ACCEPT).toContain('.zip');
  });
});

describe('uploadTaskFile', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('uploads regular files into the attachments dir with a stamped name', async () => {
    const p = await uploadTaskFile('t1', file('notes.txt', 'text/plain'));
    expect(p).toBe('/home/dev/x/pasted.txt');
    expect(uploadZip).not.toHaveBeenCalled();
    const [, dest, name] = vi.mocked(uploadFile).mock.calls[0];
    expect(dest).toBe('.claude-tasks/t1/attachments');
    expect(String(name)).toMatch(/^pasted-.+\.txt$/);
  });

  it('routes .zip through server-side extraction and returns the folder path', async () => {
    const p = await uploadTaskFile('t1', file('my repo.zip', 'application/zip'));
    expect(p).toBe('/home/dev/x/extracted-dir');
    expect(uploadFile).not.toHaveBeenCalled();
    const [, dest, name] = vi.mocked(uploadZip).mock.calls[0];
    expect(String(dest)).toMatch(/^\.claude-tasks\/t1\/attachments\/my_repo-/);
    expect(name).toBe('my_repo.zip');
  });
});

describe('imagesFromClipboard', () => {
  // Minimal DataTransferItem stub — jsdom's clipboard items aren't populated
  // for synthetic paste events, so we model just the shape the helper reads.
  function item(kind: string, type: string, file: File | null): DataTransferItem {
    return { kind, type, getAsFile: () => file } as unknown as DataTransferItem;
  }
  function data(items: DataTransferItem[]): DataTransfer {
    return { items } as unknown as DataTransfer;
  }

  it('returns [] for null clipboard data', () => {
    expect(imagesFromClipboard(null)).toEqual([]);
  });

  it('extracts only image file items', () => {
    const png = new File([''], 'x.png', { type: 'image/png' });
    const out = imagesFromClipboard(
      data([
        item('string', 'text/plain', null),
        item('file', 'image/png', png),
        item('file', 'application/pdf', new File([''], 'y.pdf', { type: 'application/pdf' })),
      ]),
    );
    expect(out).toEqual([png]);
  });

  it('skips image items whose getAsFile returns null', () => {
    expect(imagesFromClipboard(data([item('file', 'image/png', null)]))).toEqual([]);
  });

  it('filesFromClipboard returns every file item regardless of type', () => {
    const png = new File([''], 'x.png', { type: 'image/png' });
    const pdf = new File([''], 'y.pdf', { type: 'application/pdf' });
    const out = filesFromClipboard(
      data([
        item('string', 'text/plain', null), // not a file → skipped
        item('file', 'image/png', png),
        item('file', 'application/pdf', pdf),
        item('file', 'application/zip', null), // null file → skipped
      ]),
    );
    expect(out).toEqual([png, pdf]);
  });

  it('filesFromClipboard returns [] for null data', () => {
    expect(filesFromClipboard(null)).toEqual([]);
  });
});

describe('readClipboard', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  // Stub navigator.clipboard with just the surface readClipboard() touches.
  function stubClipboard(impl: Partial<Clipboard> & { read?: () => Promise<ClipboardItem[]> }) {
    vi.stubGlobal('navigator', { clipboard: impl });
  }
  function clipItem(types: string[], blobs: Record<string, Blob>): ClipboardItem {
    return { types, getType: (t: string) => Promise.resolve(blobs[t]) } as unknown as ClipboardItem;
  }

  it('reads an image blob as a File with a MIME-correct extension', async () => {
    const blob = new Blob(['x'], { type: 'image/png' });
    stubClipboard({ read: () => Promise.resolve([clipItem(['image/png'], { 'image/png': blob })]) });
    const { text, images } = await readClipboard();
    expect(text).toBe('');
    expect(images).toHaveLength(1);
    expect(images[0].type).toBe('image/png');
    expect(images[0].name).toBe('pasted.png');
  });

  it('reads text/plain items into text', async () => {
    const blob = new Blob(['hello there'], { type: 'text/plain' });
    stubClipboard({ read: () => Promise.resolve([clipItem(['text/plain'], { 'text/plain': blob })]) });
    const { text, images } = await readClipboard();
    expect(text).toBe('hello there');
    expect(images).toEqual([]);
  });

  it('falls back to readText() when read() is unavailable', async () => {
    stubClipboard({ readText: () => Promise.resolve('plain fallback') });
    const { text, images } = await readClipboard();
    expect(text).toBe('plain fallback');
    expect(images).toEqual([]);
  });

  it('falls back to readText() when read() throws', async () => {
    stubClipboard({
      read: () => Promise.reject(new Error('blocked')),
      readText: () => Promise.resolve('after throw'),
    });
    const { text, images } = await readClipboard();
    expect(text).toBe('after throw');
    expect(images).toEqual([]);
  });

  it('returns empty when the clipboard is fully unavailable', async () => {
    stubClipboard({});
    expect(await readClipboard()).toEqual({ text: '', images: [] });
  });
});

describe('fileDigest', () => {
  it('is the SHA-256 of the bytes, as hex', async () => {
    const d = await fileDigest(new File(['abc'], 'a.txt'));
    expect(d).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  });

  it('hashes a given blob once, however often it is compared', async () => {
    const f = new File(['same'], 'x.png');
    const spy = vi.spyOn(f, 'arrayBuffer');
    await fileDigest(f);
    await fileDigest(f);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('resolves null (guard fails open) without Web Crypto', async () => {
    vi.stubGlobal('crypto', {});
    try {
      expect(await fileDigest(new File(['abc'], 'b.txt'))).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('screenDuplicates', () => {
  const png = (bytes: string, name = 'image.png') => new File([bytes], name, { type: 'image/png' });

  function run(incoming: File[], existing: Array<Blob | undefined>) {
    const accepted: File[] = [];
    const dupes: File[] = [];
    let syncAccepted: File[] = [];
    screenDuplicates(incoming, existing, {
      accept: (fs) => accepted.push(...fs),
      duplicate: (f) => dupes.push(f),
    });
    syncAccepted = [...accepted];
    return { accepted, dupes, syncAccepted };
  }

  it('accepts a file of a new size synchronously, without hashing', () => {
    const fresh = png('brand-new-shot');
    const spy = vi.spyOn(fresh, 'arrayBuffer');
    const r = run([fresh], [png('old')]);
    expect(r.syncAccepted).toEqual([fresh]);
    expect(spy).not.toHaveBeenCalled();
  });

  it('rejects a byte-identical re-paste, even under a different name', async () => {
    const first = png('screenshot-bytes', 'image.png');
    const again = png('screenshot-bytes', 'image (1).png');
    const r = run([again], [first]);
    expect(r.syncAccepted).toEqual([]);
    await vi.waitFor(() => expect(r.dupes).toEqual([again]));
    expect(r.accepted).toEqual([]);
  });

  it('accepts a same-size file whose bytes differ', async () => {
    const r = run([png('bbbb')], [png('aaaa')]);
    await vi.waitFor(() => expect(r.accepted).toHaveLength(1));
    expect(r.dupes).toEqual([]);
  });

  it('dedupes within a single paste/drop, keeping the first copy', async () => {
    const a = png('twin', 'a.png');
    const b = png('twin', 'b.png');
    const c = png('loner-file');
    const r = run([a, b, c], []);
    expect(r.syncAccepted).toEqual([c]);
    await vi.waitFor(() => expect(r.dupes).toEqual([b]));
    expect(r.accepted).toEqual([c, a]);
  });

  it('ignores existing entries that carry no file', () => {
    const f = png('x');
    expect(run([f], [undefined]).syncAccepted).toEqual([f]);
  });
});

describe('docPreviewKind', () => {
  it('reads every text-like extension the attach flow accepts as text', () => {
    for (const n of ['notes.txt', 'README.md', 'a.json', 'c.yaml', 'd.yml', 'e.csv', 'f.log', 'g.ts', 'h.py', 'i.go', 'j.sql', 'k.html', 'l.env', 'm.svg', 'N.MD']) {
      expect(docPreviewKind({ name: n }), n).toBe('text');
    }
  });
  it('renders a PDF by extension or MIME', () => {
    expect(docPreviewKind({ name: 'spec.pdf' })).toBe('pdf');
    expect(docPreviewKind({ name: 'blob', type: 'application/pdf' })).toBe('pdf');
  });
  it('falls back to MIME for extension-less files', () => {
    expect(docPreviewKind({ name: 'clip', type: 'text/plain' })).toBe('text');
    expect(docPreviewKind({ name: 'data', type: 'application/json' })).toBe('text');
    expect(docPreviewKind({ name: 'x', type: 'application/octet-stream' })).toBe('none');
  });
  it('gives zips, rasters and unknowns no inline preview', () => {
    expect(docPreviewKind({ name: 'src.zip' })).toBe('none');
    expect(docPreviewKind({ name: 'photo.heic' })).toBe('none');
    expect(docPreviewKind({ name: 'model.bin' })).toBe('none');
    expect(docPreviewKind({})).toBe('none');
  });
});
