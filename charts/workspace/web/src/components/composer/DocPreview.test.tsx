import { render, screen, cleanup } from '@testing-library/preact';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AttachmentLightbox, type PreviewItem } from './AttachmentLightbox';
import { _resetEscapeStack } from '../../hooks/useEscape';
import { _resetInertCount } from '../../hooks/useFocusTrap';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  _resetEscapeStack();
  _resetInertCount();
});

function show(item: PreviewItem) {
  render(<AttachmentLightbox items={[item]} openId={item.id} onNavigate={() => {}} onClose={() => {}} />);
  return screen.getByRole('dialog');
}

describe('DocPreview inside the lightbox', () => {
  it('falls back to the info card when the File is no longer held (restored draft)', () => {
    const d = show({ id: 'x', kind: 'doc', name: 'restored.md', preview: 'text', size: 2048, type: 'text/markdown' });
    const card = d.querySelector('.lightbox-info')!;
    expect(card.textContent).toContain('restored.md');
    expect(card.textContent).toContain('2.0 KB');
    expect(card.textContent).toContain('text/markdown');
    expect(card.textContent).toContain('Preview not available');
    expect(d.querySelector('pre, object')).toBeNull();
  });

  it('says "Size unknown" and derives the type from the name when neither is known', () => {
    const d = show({ id: 'x', kind: 'doc', name: 'thing.weird', preview: 'none' });
    expect(d.textContent).toContain('Size unknown · .weird file');
    expect(d.querySelector('.lightbox-size')).toBeNull();
  });

  it('goes straight to the fallback card where the browser has no inline PDF viewer', () => {
    vi.stubGlobal('navigator', { ...navigator, pdfViewerEnabled: false });
    const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:pdf-1');
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const file = new File(['%PDF'], 'a.pdf', { type: 'application/pdf' });
    const d = show({ id: 'p', kind: 'doc', name: 'a.pdf', preview: 'pdf', file, size: file.size, type: file.type });
    expect(d.querySelector('object')).toBeNull();
    expect(d.textContent).toContain("can't show the PDF here");
    expect(screen.getByRole('link', { name: /Open in a new tab/ }).getAttribute('href')).toBe('blob:pdf-1');
    cleanup();
    expect(revoke).toHaveBeenCalledWith('blob:pdf-1');
    create.mockRestore();
    revoke.mockRestore();
  });
});
