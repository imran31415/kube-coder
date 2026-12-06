import { useEffect, useId, useRef, useState } from 'preact/hooks';
import { Modal } from '../Modal';
import { Button } from '../primitives/Button';
import { Icon } from '../Icon';
import { formatBytes } from '../../util/formatBytes';
import { DocPreview, type DocSlide } from './DocPreview';
import './AttachmentLightbox.css';

/** One slide: an image (a composer attachment's object URL, or a transcript
 *  image's served URL) or a non-image attachment shown by <DocPreview>. */
export type PreviewItem =
  | { id: string; kind?: 'image'; name: string; src: string; size?: number }
  | ({ id: string; kind: 'doc' } & DocSlide);

export interface AttachmentLightboxProps {
  items: PreviewItem[];
  /** id of the item on screen, or null when closed. */
  openId: string | null;
  onNavigate: (id: string) => void;
  onClose: () => void;
  /** Present on composer attachments: shows a Remove action in the dialog. */
  onRemove?: (id: string) => void;
}

/**
 * Full-size preview of an attached (or sent) image or document. Built on the shared
 * <Modal>, so it inherits the focus trap, Esc-to-close, scroll lock, inert
 * background and focus return to the trigger every other dialog has. Adds
 * ←/→ (and on-screen arrows) through every attachment in order, images and
 * docs together, a "2 of 4" counter, and an optional Remove so a wrong or
 * doubled file can be dropped from the same place it was spotted.
 */
export function AttachmentLightbox({ items, openId, onNavigate, onClose, onRemove }: AttachmentLightboxProps) {
  const headingId = useId();
  const index = openId ? items.findIndex((i) => i.id === openId) : -1;
  const item = index >= 0 ? items[index] : null;
  const open = !!item;
  const many = items.length > 1;
  const doc = item?.kind === 'doc' ? item : null;
  // Sizes the dialog per slide type: a text pane or PDF wants a big fixed box,
  // the info card a small one, an image its own size.
  const docClass = doc ? ` is-doc is-${doc.file ? doc.preview : 'none'}` : '';
  const size = item ? (item.kind === 'doc' ? (item.size ?? item.file?.size) : item.size) : undefined;

  function step(delta: number) {
    if (!many || index < 0) return;
    onNavigate(items[(index + delta + items.length) % items.length].id);
  }

  // ←/→ from anywhere while open — focus sits on one of the dialog's buttons,
  // none of which use the arrow keys themselves.
  const stepRef = useRef(step);
  stepRef.current = step;
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        stepRef.current(e.key === 'ArrowLeft' ? -1 : 1);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  return (
    <Modal open={open} onClose={onClose} labelledBy={headingId} width={1600} class={`lightbox${docClass}`}>
      {item && (
        <>
          <div class="lightbox-head">
            <div class="lightbox-title">
              <h2 id={headingId} class="lightbox-name" title={item.name}>
                {item.name}
              </h2>
              {size != null && <span class="lightbox-size">{formatBytes(size)}</span>}
            </div>
            {many && (
              <span class="lightbox-count" aria-live="polite">
                {index + 1} of {items.length}
              </span>
            )}
            <div class="lightbox-actions">
              {onRemove && (
                <Button variant="ghost" size="sm" onClick={() => onRemove(item.id)}>
                  <Icon name="trash" size={13} /> <span class="lightbox-btn-label">Remove</span>
                </Button>
              )}
              <Button variant="ghost" size="sm" iconOnly onClick={onClose} aria-label="Close preview" title="Close (Esc)">
                <Icon name="close" size={14} />
              </Button>
            </div>
          </div>
          {/* Clicking the empty stage around the picture closes, like the scrim. */}
          <div
            class={`lightbox-stage${doc ? ' is-doc' : ''}`}
            onClick={(e) => {
              if (e.target === e.currentTarget) onClose();
            }}
          >
            {many && (
              <button type="button" class="lightbox-nav is-prev" onClick={() => step(-1)} aria-label="Previous attachment" title="Previous (←)">
                <Icon name="chevron-left" size={20} />
              </button>
            )}
            {item.kind === 'doc' ? (
              <DocPreview key={item.id} slide={item} />
            ) : (
              <img class="lightbox-img" src={item.src} alt={item.name} />
            )}
            {many && (
              <button type="button" class="lightbox-nav is-next" onClick={() => step(1)} aria-label="Next attachment" title="Next (→)">
                <Icon name="chevron-right" size={20} />
              </button>
            )}
          </div>
        </>
      )}
    </Modal>
  );
}

/**
 * State + wiring for a lightbox over a list of images. Returns `open(id, el)`
 * for the thumbnail buttons and the `lightbox` element to render.
 *
 * Removing from inside the dialog advances to the next image (or the previous
 * one at the end) and closes once none are left. An item that disappears from
 * outside (✕ on its chip, or the message being sent) closes the dialog too.
 * When the thumbnail that opened it is gone by close time, focus goes to
 * `fallbackFocus` (the composer) rather than being dropped on <body>.
 */
export function useAttachmentPreview(
  items: PreviewItem[],
  opts: { onRemove?: (id: string) => void; fallbackFocus?: () => HTMLElement | null } = {},
) {
  const [openId, setOpenId] = useState<string | null>(null);
  const present = !!openId && items.some((i) => i.id === openId);

  useEffect(() => {
    if (openId && !present) setOpenId(null);
  }, [openId, present]);

  // Runs after the Modal's focus trap has handed focus back to its trigger; if
  // that trigger no longer exists, focus would otherwise be lost to <body>.
  const wasOpen = useRef(false);
  const fallbackRef = useRef(opts.fallbackFocus);
  fallbackRef.current = opts.fallbackFocus;
  useEffect(() => {
    if (present) {
      wasOpen.current = true;
      return;
    }
    if (!wasOpen.current) return;
    wasOpen.current = false;
    const t = setTimeout(() => {
      const a = document.activeElement;
      if (!a || a === document.body) fallbackRef.current?.()?.focus();
    }, 0);
    return () => clearTimeout(t);
  }, [present]);

  function open(id: string, trigger?: HTMLElement | null) {
    // Focus the thumbnail first so the focus trap records it as the element to
    // return to — Safari and Firefox on macOS don't focus a button on click.
    trigger?.focus();
    setOpenId(id);
  }

  function remove(id: string) {
    const i = items.findIndex((x) => x.id === id);
    const next = items[i + 1] ?? items[i - 1] ?? null;
    opts.onRemove?.(id);
    setOpenId(next ? next.id : null);
  }

  const lightbox = (
    <AttachmentLightbox
      items={items}
      openId={present ? openId : null}
      onNavigate={setOpenId}
      onClose={() => setOpenId(null)}
      onRemove={opts.onRemove ? remove : undefined}
    />
  );
  return { open, openId: present ? openId : null, lightbox };
}
