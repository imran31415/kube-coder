import { useEffect, useRef, useState } from 'preact/hooks';
import type { RefObject } from 'preact';

/**
 * Auto-grow + expand/collapse for a chat composer <textarea>, shared by the
 * Hypervisor chat and the Builds "Send message" tab.
 *
 * Design (see the PR for the research behind it):
 *  - Auto-grow from one line up to a cap RELATIVE TO THE CHAT PANE (45%,
 *    never under six lines), then scroll inside the box. A fixed px cap is what
 *    made long drafts painful: 200px is ~8 lines on a 1400px monitor and most
 *    of the screen on a phone with the keyboard up.
 *  - An explicit expand toggle on top (Zulip-style): the composer takes ~80%
 *    of the pane for writing/reviewing a long prompt, the transcript shrinks
 *    but stays visible. Shown only once the draft is 3+ lines or overflowing.
 *  - Only the toggle animates. Per-keystroke growth is applied in one rAF so
 *    the intermediate `height: auto` used to measure is never painted (#348).
 */

/** Share of the pane the auto-grown composer may take before it scrolls. */
export const AUTO_CAP_RATIO = 0.45;
/** Share of the pane the expanded composer (card, not just the textarea) fills. */
export const EXPANDED_RATIO = 0.8;
/** The auto-grow cap never drops below this many lines, however small the pane. */
export const MIN_CAP_LINES = 6;
/** Drafts at least this many lines tall get the expand toggle. */
export const TOGGLE_LINES = 3;

export interface ComposerMetrics {
  /** Height of the chat pane the composer lives in (0 if unknown). */
  pane: number;
  /** Visual-viewport height — smaller than the pane when an iOS keyboard overlays it. */
  viewport?: number;
  lineHeight: number;
  /** Textarea vertical padding + border. */
  padY: number;
  borderY: number;
  /** textarea.scrollHeight measured at `height: auto`. */
  scrollHeight: number;
  /** Composer card height minus the textarea (attachments row, tool bar…). */
  chrome: number;
}

export interface ComposerLayout {
  /** Height to give the textarea (border-box px). */
  height: number;
  /** The auto-grow cap in force. */
  cap: number;
  /** Lines of text in the draft. */
  lines: number;
  /** Tall enough (or overflowing) to offer the expand toggle. */
  tall: boolean;
}

/** Pure sizing rule — exported for unit tests. */
export function composerLayout(m: ComposerMetrics, expanded: boolean): ComposerLayout {
  const lh = m.lineHeight > 0 ? m.lineHeight : 20;
  const candidates = [m.pane, m.viewport].filter((v): v is number => typeof v === 'number' && v > 0);
  const basis = candidates.length ? Math.min(...candidates) : 0;
  const minCap = Math.round(MIN_CAP_LINES * lh + m.padY + m.borderY);
  const cap = Math.max(minCap, Math.round(basis * AUTO_CAP_RATIO));
  const natural = Math.ceil(m.scrollHeight + m.borderY);
  const lines = Math.max(1, Math.floor((m.scrollHeight - m.padY) / lh + 0.1));
  const auto = Math.min(natural, cap);
  const height = expanded
    ? Math.max(auto, minCap, Math.round(basis * EXPANDED_RATIO - m.chrome))
    : auto;
  return { height, cap, lines, tall: lines >= TOGGLE_LINES || natural > cap + 1 };
}

export type ResizePhase = 'before' | 'after' | 'end';

export interface ComposerSizeOptions {
  textareaRef: RefObject<HTMLTextAreaElement>;
  /** The chat pane the caps are a share of. */
  paneRef: RefObject<HTMLElement>;
  /** The composer card whose height EXPANDED_RATIO targets. Defaults to the
   *  textarea's parent. */
  composerRef?: RefObject<HTMLElement>;
  /** The draft — re-measured whenever it changes. */
  value: string;
  /** Bracket every height write, so a host with a scroller above the composer
   *  can keep a reader glued to the bottom: 'before' (nothing written yet),
   *  'after' (target height set) and 'end' (any toggle animation finished). */
  onResize?: (phase: ResizePhase) => void;
}

const ANIM_CLASS = 'composer-input--animating';
const ANIM_FALLBACK_MS = 400;

function reducedMotion(): boolean {
  return typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function px(v: string): number {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : 0;
}

export function useComposerSize({ textareaRef, paneRef, composerRef, value, onResize }: ComposerSizeOptions) {
  const [expanded, setExpanded] = useState(false);
  const [tall, setTall] = useState(false);
  const expandedRef = useRef(expanded);
  expandedRef.current = expanded;
  const onResizeRef = useRef(onResize);
  onResizeRef.current = onResize;
  // Set by toggle(): animate the next measure and put the caret back after it.
  const animateNext = useRef(false);
  const caretRef = useRef<{ start: number; end: number; dir: 'forward' | 'backward' | 'none'; focused: boolean } | null>(null);
  const endAnim = useRef<(() => void) | null>(null);

  function restoreCaret(ta: HTMLTextAreaElement) {
    const c = caretRef.current;
    caretRef.current = null;
    if (!c || !c.focused) return;
    try {
      ta.focus({ preventScroll: true });
      // Re-setting the selection on a focused field scrolls it back into view
      // after the box changed height under it.
      ta.setSelectionRange(c.start, c.end, c.dir);
    } catch {
      /* detached / disabled */
    }
  }

  function measure(animate: boolean) {
    const ta = textareaRef.current;
    if (!ta) return;
    endAnim.current?.();
    const cs = getComputedStyle(ta);
    const fontSize = px(cs.fontSize) || 14;
    const lineHeight = px(cs.lineHeight) || fontSize * 1.5; // 'normal' → fallback
    const padY = px(cs.paddingTop) + px(cs.paddingBottom);
    const borderY = px(cs.borderTopWidth) + px(cs.borderBottomWidth);
    const prev = ta.offsetHeight;
    const card = composerRef?.current ?? ta.parentElement;
    const chrome = card ? Math.max(0, card.offsetHeight - prev) : 0;
    const scrollTop = ta.scrollTop;
    const notify = onResizeRef.current;
    notify?.('before');

    ta.style.height = 'auto';
    const layout = composerLayout(
      {
        pane: paneRef.current?.clientHeight ?? 0,
        viewport: typeof window !== 'undefined' ? window.visualViewport?.height : undefined,
        lineHeight,
        padY,
        borderY,
        scrollHeight: ta.scrollHeight,
        chrome,
      },
      expandedRef.current,
    );
    setTall(layout.tall);

    const target = `${layout.height}px`;
    if (animate && prev > 0 && Math.abs(prev - layout.height) > 1 && !reducedMotion()) {
      // FLIP-style: start from the painted height, then transition to the
      // target. Only the explicit toggle takes this path.
      ta.style.height = `${prev}px`;
      void ta.offsetHeight;
      ta.classList.add(ANIM_CLASS);
      ta.style.height = target;
      ta.scrollTop = scrollTop;
      let timer = 0;
      const onEnd = (e: TransitionEvent) => {
        if (e.target === ta && e.propertyName === 'height') done();
      };
      const done = () => {
        endAnim.current = null;
        clearTimeout(timer);
        ta.removeEventListener('transitionend', onEnd);
        ta.classList.remove(ANIM_CLASS);
        restoreCaret(ta);
        onResizeRef.current?.('end');
      };
      ta.addEventListener('transitionend', onEnd);
      timer = window.setTimeout(done, ANIM_FALLBACK_MS);
      endAnim.current = done;
      notify?.('after');
      return;
    }
    ta.style.height = target;
    // Measuring at height:auto clamps scrollTop to 0; without this a long,
    // scrolled draft jumped back to its first line on every keystroke.
    ta.scrollTop = scrollTop;
    restoreCaret(ta);
    notify?.('after');
    notify?.('end');
  }
  const measureRef = useRef(measure);
  measureRef.current = measure;

  const showToggle = expanded || tall;

  // Re-measure when the draft changes, on toggle, and when the toggle's own
  // appearance narrows the textarea (which can re-wrap a line).
  useEffect(() => {
    const animate = animateNext.current;
    animateNext.current = false;
    if (typeof requestAnimationFrame !== 'function') {
      measureRef.current(false);
      return;
    }
    const raf = requestAnimationFrame(() => measureRef.current(animate));
    return () => cancelAnimationFrame(raf);
  }, [value, expanded, showToggle]);

  // The caps are a share of the pane, so follow it: window resize, the side
  // panel being dragged, a soft keyboard opening (visualViewport).
  useEffect(() => {
    const pane = paneRef.current;
    let raf = 0;
    const kick = () => {
      if (typeof requestAnimationFrame !== 'function') return;
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => measureRef.current(false));
    };
    const ro = pane && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(kick) : null;
    if (pane) ro?.observe(pane);
    const vv = typeof window !== 'undefined' ? window.visualViewport : null;
    vv?.addEventListener('resize', kick);
    return () => {
      ro?.disconnect();
      vv?.removeEventListener('resize', kick);
      cancelAnimationFrame(raf);
      endAnim.current?.();
    };
    // paneRef is a stable ref object.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function setMode(next: boolean) {
    if (next === expandedRef.current) return;
    const ta = textareaRef.current;
    caretRef.current = ta
      ? {
          start: ta.selectionStart,
          end: ta.selectionEnd,
          dir: (ta.selectionDirection as 'forward' | 'backward' | 'none') || 'none',
          focused: document.activeElement === ta,
        }
      : null;
    animateNext.current = true;
    expandedRef.current = next;
    setExpanded(next);
  }

  const toggle = () => setMode(!expandedRef.current);
  const collapse = () => setMode(false);

  /** Composer keydown: Ctrl/Cmd+Shift+E toggles; Esc collapses an expanded
   *  composer unless something earlier (the slash menu) already claimed it.
   *  Returns true when the key was handled. */
  function onKeyDown(e: KeyboardEvent): boolean {
    if (e.isComposing) return false;
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.key.toLowerCase() === 'e') {
      e.preventDefault();
      toggle();
      return true;
    }
    if (e.key === 'Escape' && expandedRef.current && !e.defaultPrevented) {
      e.preventDefault();
      // Keep it from also reaching window-level Esc handlers (useEscape).
      e.stopPropagation();
      collapse();
      return true;
    }
    return false;
  }

  return { expanded, showToggle, toggle, collapse, onKeyDown };
}
