import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import './SearchSelect.css';

/**
 * A select you can type into.
 *
 * A native `<select>` is fine for five fixed options and hostile for fifty:
 * the only way to reach an entry is to scroll a list you cannot filter, and on
 * mobile the equivalent was a horizontally-scrolling chip rail — every option
 * off-screen, no way to jump. Both get worse exactly as a workspace gets more
 * useful, because the lists are projects, folders and models.
 *
 * So: a button showing the current choice, and a popover with a filter box.
 * Type to narrow, arrows to move, Enter to pick, Escape to leave. Nothing is
 * hidden behind the filter — clearing it shows everything again.
 *
 * ## Why the popover is `position: fixed`
 *
 * The chat toolbar sets `overflow-x: auto` at ≤390px so the pill row can
 * scroll instead of clipping. An absolutely-positioned popover inside it is
 * then clipped by that same overflow — measured on a 390px viewport, the
 * option list was cut to the search box alone, which is the one width where
 * this component matters most. Fixed positioning is not clipped by ancestor
 * overflow, so the popover is placed from the trigger's viewport rect and
 * clamped to stay on screen.
 *
 * ## Why not a plain `<input list=…>`
 *
 * `<datalist>` is the tempting one-liner, and its filtering, styling and
 * keyboard behaviour differ per browser with no way to correct any of it. It
 * also cannot show a secondary hint per row, which is what makes the folder
 * picker readable ("(git)") and the project picker unambiguous.
 *
 * ## Inline mode, and touch screens
 *
 * `position: fixed` is only placed against the viewport while no ancestor has
 * a `transform`. The phone Chat settings sheet slides up with one
 * (`.sheet-open { transform: translateY(0) }`) and so does the phone Chats
 * drawer (`translateX(0)`), and either makes itself the box a fixed child is
 * placed in: the list landed the sheet's own top offset lower — 422px on a
 * 390×844 phone, entirely below the screen (#904 regressed #819). Pass
 * `inline` there: the list renders in normal flow under the trigger, so no
 * coordinates are involved, and nothing that scrolls or resizes the page can
 * strand it, so it does not close on either.
 *
 * On a touch screen (`(pointer: coarse)`) the filter is not focused on open —
 * that raised the keyboard over a list of three models, and on Android the
 * keyboard's resize closed the list — and it is only shown when the list is
 * long enough to need it (more than {@link TOUCH_FILTER_MIN} rows), or when a
 * typed value is a legitimate answer (`allowCustom`).
 */

export interface SearchOption {
  value: string;
  label: string;
  /** Secondary text, shown dimmed after the label. Never matched against. */
  hint?: string;
}

export interface SearchSelectProps {
  options: SearchOption[];
  value: string;
  onChange: (value: string) => void;
  /** Accessible name. Required — this renders as a button, not a labelled input. */
  ariaLabel: string;
  /** Shown when `value` matches no option and no custom value is allowed. */
  placeholder?: string;
  disabled?: boolean;
  title?: string;
  class?: string;
  /** Text for the row that clears the selection. Omitted when undefined. */
  emptyLabel?: string;
  /**
   * Let the typed text be committed as-is when it matches nothing.
   *
   * The folder picker needs it: `/api/workspace/dirs` only lists folders under
   * the server root, so a custom HYPERVISOR_WORKDIR is a legitimate value that
   * will never appear in the options.
   */
  allowCustom?: boolean;
  /**
   * Render the list in normal flow under the trigger instead of as a fixed
   * popover, and never auto-close it on a page scroll or resize. Use it inside
   * any transformed container (the phone BottomSheet and Chats drawer).
   */
  inline?: boolean;
  /**
   * Open the list as soon as it mounts — for a picker revealed by another
   * control ("More models…"), where one tap should show the options rather
   * than a second button to tap.
   */
  defaultOpen?: boolean;
}

/** On a touch screen the filter box only appears above this many rows. */
export const TOUCH_FILTER_MIN = 8;

/**
 * True on a touch-first device. Read per open rather than once at import, so a
 * test (or a convertible changing mode) sees the current answer.
 */
export function isCoarsePointer(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(pointer: coarse)').matches
  );
}

/** Case-insensitive substring over the label and the value. */
function matches(option: SearchOption, query: string): boolean {
  if (!query) return true;
  const q = query.toLowerCase();
  return (
    option.label.toLowerCase().includes(q) || option.value.toLowerCase().includes(q)
  );
}

/**
 * Scroll `list` by the least amount that brings row `index` fully into view
 * (#814). Moves the list only — `scrollIntoView` may also scroll the page when
 * the popover runs past the viewport, and a page scroll closes the popover.
 * Row offsets are measured from the list (`.ss-list` is `position: relative`).
 */
function keepRowVisible(list: HTMLElement, index: number): void {
  const row = list.children[index] as HTMLElement | undefined;
  if (!row) return;
  // The list's top padding — the first row's offset — kept as breathing room
  // so a row brought into view does not sit flush against the edge.
  const pad = (list.firstElementChild as HTMLElement).offsetTop;
  const top = row.offsetTop - pad;
  const bottom = row.offsetTop + row.offsetHeight + pad;
  if (top < list.scrollTop) list.scrollTop = top;
  else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
}

export function SearchSelect({
  options,
  value,
  onChange,
  ariaLabel,
  placeholder = 'Select…',
  disabled = false,
  title,
  class: klass,
  emptyLabel,
  allowCustom = false,
  inline = false,
  defaultOpen = false,
}: SearchSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const [rect, setRect] = useState<{ left: number; top: number; width: number } | null>(null);
  // Sampled when the list opens (see isCoarsePointer).
  const [coarse, setCoarse] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const popRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  // Set when the keyboard moved the highlight (arrows, or typing resetting it
  // to the first match), so the effect below scrolls it into view. Never set
  // by hover — see that effect.
  const followCursorRef = useRef(false);
  // Where the pointer last moved over the list. Chrome re-fires hover events
  // when rows slide under a pointer that is resting still — the list scrolling
  // to follow the keyboard, or a filter re-rendering it — and treating those
  // as the reader pointing stole the highlight back from the arrow keys (and
  // made Enter pick the hovered row instead of the first match).
  const pointerRef = useRef<{ x: number; y: number } | null>(null);
  // Document-global ids would collide the moment two of these render together,
  // which on the chat toolbar is always.
  const listId = useId();

  const rows = useMemo(() => {
    const filtered = options.filter((o) => matches(o, query));
    if (emptyLabel !== undefined && matches({ value: '', label: emptyLabel }, query)) {
      return [{ value: '', label: emptyLabel }, ...filtered];
    }
    return filtered;
  }, [options, query, emptyLabel]);

  // Touch: a short list is quicker to tap than to search, and a filter box is
  // one more thing that can summon the keyboard. A typed custom value is a real
  // answer, so a picker that allows one keeps its box.
  const totalRows = options.length + (emptyLabel !== undefined ? 1 : 0);
  const showFilter = !coarse || allowCustom || totalRows > TOUCH_FILTER_MIN;

  const selected = options.find((o) => o.value === value);
  const buttonText =
    selected?.label ?? (value ? value : emptyLabel !== undefined ? emptyLabel : placeholder);

  const close = useCallback(() => {
    setOpen(false);
    setQuery('');
    setCursor(0);
    setRect(null);
  }, []);

  /** Place the popover under the trigger, clamped into the viewport. */
  const place = useCallback(() => {
    const el = triggerRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const width = Math.max(r.width, 220);
    const maxLeft = Math.max(8, window.innerWidth - width - 8);
    setRect({ left: Math.min(r.left, maxLeft), top: r.bottom + 4, width });
  }, []);

  // Mount-only: a picker revealed by another control starts open. The press
  // that revealed it has already ended, so the outside-press guard is not
  // tripped by it.
  useEffect(() => {
    if (!defaultOpen || disabled) return;
    setCoarse(isCoarsePointer());
    if (!inline) place();
    setOpen(true);
  }, []);

  const commit = useCallback(
    (next: string) => {
      onChange(next);
      close();
    },
    [onChange, close],
  );

  // Opening focuses the filter box: the whole point is that you can start
  // typing immediately rather than hunting the list. Not on a touch screen,
  // where focusing it raises the keyboard over the list (and on Android the
  // keyboard's resize used to close it) — tapping the box still does.
  useEffect(() => {
    if (open && !coarse) inputRef.current?.focus();
  }, [open, coarse]);

  // An inline list grows the container it sits in; bring it into view there.
  // Only the nearest scroller moves (the sheet body), and an inline list does
  // not close on scroll, so this cannot shut it.
  useEffect(() => {
    if (!open || !inline) return;
    const pop = popRef.current;
    if (pop && typeof pop.scrollIntoView === 'function') pop.scrollIntoView({ block: 'nearest' });
  }, [open, inline]);

  // A fixed popover does not travel with its trigger, so anything that moves
  // the trigger has to close it rather than leave it stranded. An inline list
  // travels with it, so it has nothing to close for.
  useEffect(() => {
    if (!open || inline) return;
    const onResize = () => close();
    // Capture phase, so this hears a scroll on *any* element — including the
    // option list itself. Scrolling the list to reach an entry below the fold
    // fired this and closed the popover under the pointer, leaving typing as
    // the only way to reach an option. Only a scroll outside the popover can
    // have moved the trigger.
    const onScroll = (e: Event) => {
      if (popRef.current?.contains(e.target as Node)) return;
      close();
    };
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.removeEventListener('resize', onResize);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, inline, close]);

  // Close on an outside press. Pointerdown rather than click so a press that
  // starts outside and ends inside cannot leave it open.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: Event) => {
      if (!rootRef.current?.contains(e.target as Node)) close();
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [open, close]);

  // Keep the highlighted row on screen while the keyboard drives it (#814).
  // Arrows past the fold otherwise highlighted a row nobody could see, and a
  // filter typed after scrolling left the first match — the one Enter picks —
  // above the visible part of the list. Not on hover: the row under the pointer
  // is already visible, and scrolling there would slide a new row under a
  // resting pointer, re-highlight it, and scroll again.
  //
  // A layout effect, so it runs in the same commit as the render that moved
  // the highlight: the row is never painted off-screen, and with key repeat a
  // deferred effect from the previous keystroke cannot consume the flag meant
  // for this one (it left the list scrolled one row short).
  useLayoutEffect(() => {
    if (!followCursorRef.current) return;
    followCursorRef.current = false;
    if (listRef.current) keepRowVisible(listRef.current, cursor);
  }, [cursor, query]);

  function onKey(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      close();
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!rows.length) return;
      const delta = e.key === 'ArrowDown' ? 1 : -1;
      const next = (cursor + delta + rows.length) % rows.length;
      // Only flag a real move: an unchanged cursor runs no effect, and a flag
      // left standing would make the next hover scroll the list.
      if (next !== cursor) followCursorRef.current = true;
      setCursor(next);
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      const row = rows[cursor];
      if (row) commit(row.value);
      // A typed value that matches nothing is still a real answer for the
      // folder picker, whose options never include a custom workdir.
      else if (allowCustom && query.trim()) commit(query.trim());
    }
  }

  return (
    <div class={['ss', inline ? 'ss-inline' : '', klass || ''].filter(Boolean).join(' ')} ref={rootRef}>
      <button
        type="button"
        class="ss-trigger"
        disabled={disabled}
        title={title}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        ref={triggerRef}
        onClick={() => {
          if (open) return close();
          setCoarse(isCoarsePointer());
          if (!inline) place();
          setOpen(true);
        }}
      >
        <span class={`ss-value${selected || value ? '' : ' ss-value-empty'}`}>{buttonText}</span>
        <span class="ss-caret" aria-hidden="true">▾</span>
      </button>

      {open && (
        <div
          class="ss-pop"
          ref={popRef}
          style={
            rect && !inline
              ? { left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px` }
              : undefined
          }
          // The pickers sit inside <label>s; a click that lands on the list's
          // own padding would otherwise be forwarded to the trigger and shut
          // the list it came from.
          onClick={inline ? (e) => e.preventDefault() : undefined}
        >
          {showFilter && (
            <input
              ref={inputRef}
              class="ss-input"
              type="text"
              value={query}
              placeholder="Type to search…"
              aria-label={`Search ${ariaLabel}`}
              aria-controls={listId}
              aria-autocomplete="list"
              role="combobox"
              aria-expanded={true}
              onInput={(e) => {
                followCursorRef.current = true; // bring the first match into view
                setQuery((e.target as HTMLInputElement).value);
                setCursor(0);
              }}
              onKeyDown={onKey}
            />
          )}
          <ul class="ss-list" id={listId} role="listbox" aria-label={ariaLabel} ref={listRef}>
            {rows.map((o, i) => (
              <li
                key={o.value || '__empty__'}
                role="option"
                aria-selected={o.value === value}
                class={[
                  'ss-opt',
                  i === cursor ? 'ss-opt-cursor' : '',
                  o.value === value ? 'ss-opt-on' : '',
                ]
                  .filter(Boolean)
                  .join(' ')}
                // Mouse-down, not click: a click fires after blur, by which
                // point the outside-press handler has already closed the popup.
                onMouseDown={(e) => {
                  e.preventDefault();
                  commit(o.value);
                }}
                // Only a pointer that really moved takes the highlight — see
                // pointerRef for the hover events a resting pointer re-fires.
                onMouseMove={(e) => {
                  const last = pointerRef.current;
                  if (last && last.x === e.clientX && last.y === e.clientY) return;
                  pointerRef.current = { x: e.clientX, y: e.clientY };
                  setCursor(i);
                }}
              >
                <span class="ss-opt-label">{o.label}</span>
                {o.hint && <span class="ss-opt-hint">{o.hint}</span>}
              </li>
            ))}
            {rows.length === 0 && (
              <li class="ss-empty" role="presentation">
                {allowCustom && query.trim()
                  ? `Press Enter to use “${query.trim()}”`
                  : 'No matches'}
              </li>
            )}
          </ul>
        </div>
      )}
    </div>
  );
}
