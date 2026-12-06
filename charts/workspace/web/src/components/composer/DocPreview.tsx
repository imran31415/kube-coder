import type { ComponentChildren } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import { Icon } from '../Icon';
import { formatBytes } from '../../util/formatBytes';
import { readTextPreview, type DocPreviewKind } from './textPreview';

export interface DocSlide {
  name: string;
  /** How to show it; decided by the composer from the name and MIME type. */
  preview: DocPreviewKind;
  /** The attached bytes. Absent when the File is no longer held (e.g. a draft
   *  restored without it), which falls back to the info card. */
  file?: Blob;
  size?: number;
  type?: string;
}

/**
 * The body of a non-image slide in the attachment lightbox: a text file's
 * contents, an inline PDF, or an info card when neither is possible. Callers
 * key it by attachment id, so moving to another slide unmounts it — which is
 * what revokes a PDF's object URL and drops a stale text read.
 */
export function DocPreview({ slide }: { slide: DocSlide }) {
  if (!slide.file) return <InfoCard slide={slide} reason="Preview not available: the file is no longer in this tab." />;
  if (slide.preview === 'text') return <TextSlide slide={slide} file={slide.file} />;
  if (slide.preview === 'pdf') return <PdfSlide slide={slide} file={slide.file} />;
  return <InfoCard slide={slide} reason="Preview not available for this file type" />;
}

function TextSlide({ slide, file }: { slide: DocSlide; file: Blob }) {
  const [state, setState] = useState<
    { s: 'loading' } | { s: 'ready'; text: string; notice: string | null } | { s: 'binary' } | { s: 'error' }
  >({ s: 'loading' });

  useEffect(() => {
    let live = true;
    readTextPreview(file)
      .then((r) => live && setState(r.binary ? { s: 'binary' } : { s: 'ready', text: r.text, notice: r.notice }))
      .catch(() => live && setState({ s: 'error' }));
    return () => {
      live = false;
    };
  }, [file]);

  if (state.s === 'binary') return <InfoCard slide={slide} reason="Preview not available: this file isn't plain text." />;
  if (state.s === 'error') return <InfoCard slide={slide} reason="Preview not available: the file couldn't be read." />;
  return (
    <div class="lightbox-doc lightbox-text">
      {state.s === 'ready' && state.notice && <div class="lightbox-doc-note">{state.notice}</div>}
      {/* Plain text only: the contents are a child text node, never markup. */}
      <pre class="lightbox-text-body" tabIndex={0} aria-label={`Contents of ${slide.name}`} aria-busy={state.s === 'loading'}>
        {state.s === 'ready' ? state.text || '(empty file)' : 'Loading…'}
      </pre>
    </div>
  );
}

function PdfSlide({ slide, file }: { slide: DocSlide; file: Blob }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    const u = URL.createObjectURL(file);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [file]);
  if (!url) return <div class="lightbox-doc lightbox-pdf" aria-busy="true" />;

  const openLink = (
    <a class="lightbox-info-action" href={url} target="_blank" rel="noopener noreferrer">
      <Icon name="link" size={13} /> Open in a new tab
    </a>
  );
  // Browsers that report no inline PDF viewer (most mobile ones) go straight
  // to the card; for the rest, <object> shows the card itself if it can't render.
  const nav = typeof navigator !== 'undefined' ? (navigator as Navigator & { pdfViewerEnabled?: boolean }) : null;
  const fallback = <InfoCard slide={slide} reason="This browser can't show the PDF here." action={openLink} />;
  if (nav?.pdfViewerEnabled === false) return fallback;
  return (
    <object class="lightbox-doc lightbox-pdf" data={url} type="application/pdf" aria-label={slide.name}>
      {fallback}
    </object>
  );
}

function typeLabel(slide: DocSlide): string {
  if (slide.type) return slide.type;
  const dot = slide.name.lastIndexOf('.');
  return dot > 0 && dot < slide.name.length - 1 ? `.${slide.name.slice(dot + 1).toLowerCase()} file` : 'Unknown type';
}

function InfoCard({ slide, reason, action }: { slide: DocSlide; reason: string; action?: ComponentChildren }) {
  const size = slide.size ?? slide.file?.size;
  return (
    <div class="lightbox-doc lightbox-info">
      <span class="lightbox-info-icon" aria-hidden="true">
        <Icon name="files" size={28} />
      </span>
      <div class="lightbox-info-name" title={slide.name}>
        {slide.name}
      </div>
      <div class="lightbox-info-meta">
        {size != null ? formatBytes(size) : 'Size unknown'} · {typeLabel(slide)}
      </div>
      <p class="lightbox-info-note">{reason}</p>
      {action}
    </div>
  );
}
