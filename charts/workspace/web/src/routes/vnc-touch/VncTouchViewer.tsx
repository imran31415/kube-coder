/**
 * Touch VNC viewer (#1113): noVNC's RFB client drawing the in-pod desktop,
 * under a dashboard-owned touch layer — trackpad mode with a local cursor,
 * press-and-hold drag, and a compact floating bar for modifiers, keys, the
 * soft keyboard and clipboard.
 *
 * Opened at the SPA route /vnc-touch (see config/vncViewer.ts for when). It
 * connects over the same `/websockify` path stock noVNC uses, so it sits
 * behind the same ingress auth.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { JSX } from 'preact';
import { classicVncUrl, vncWsPath } from '../../api/tasks';
import { setVncViewerPref } from '../../config/vncViewer';
import { useVisualViewport } from '../../hooks/useVisualViewport';
import { noVncBackend, type VncBackend, type VncSession } from './backend';
import { TouchInputController, type FrameRect } from './controller';
import type { GestureMode } from './gestures';
import { heldModifiers, printableKeyModifiers } from './keyboard';
import { MODIFIERS, type Modifier, type ModifierState } from './modifiers';
import { loadToolbarState, saveToolbarState, type ToolbarState } from './toolbarState';
import './vncTouch.css';

/** WebSocket URL for websockify, on this page's host. */
export function vncWebSocketUrl(loc: Pick<Location, 'protocol' | 'host'>, wsPath = vncWsPath()): string {
  return `${loc.protocol === 'https:' ? 'wss:' : 'ws:'}//${loc.host}/${wsPath}`;
}

/**
 * Text kept in the hidden keyboard textarea. A soft keyboard's Backspace on an
 * empty field sends nothing on some Android keyboards; with a few characters
 * present it always edits the value, and the diff becomes a BackSpace.
 */
const SENTINEL = '    ';

const MOD_LABEL: Record<Modifier, string> = { ctrl: 'Ctrl', alt: 'Alt', super: 'Super', shift: 'Shift' };

const KEY_BUTTONS: { key: string; label: string; aria: string }[] = [
  { key: 'Escape', label: 'Esc', aria: 'Escape' },
  { key: 'Tab', label: 'Tab', aria: 'Tab' },
  { key: 'ArrowLeft', label: '←', aria: 'Left arrow' },
  { key: 'ArrowUp', label: '↑', aria: 'Up arrow' },
  { key: 'ArrowDown', label: '↓', aria: 'Down arrow' },
  { key: 'ArrowRight', label: '→', aria: 'Right arrow' },
];

type Status = 'connecting' | 'connected' | 'disconnected';

/**
 * True when every character fits the RFB clipboard. x11vnc has no extended
 * (UTF-8) clipboard, so noVNC sends Latin-1 and turns anything above U+00FF
 * into '?': iOS smart quotes, dashes, € and emoji would all arrive broken.
 */
export function fitsRemoteClipboard(text: string): boolean {
  for (const ch of text) if ((ch.codePointAt(0) ?? 0) > 0xff) return false;
  return true;
}

/** “text” for a confirmation: whitespace folded, long text cut, with the
 *  length when cut. */
export function clipPreview(text: string): string {
  const chars = [...text.replace(/\s+/g, ' ').trim()];
  const n = [...text].length;
  return chars.length <= 40 ? `“${chars.join('')}”` : `“${chars.slice(0, 32).join('')}…” (${n} chars)`;
}

/**
 * What to send for a change of the hidden input from `before` to `after`:
 * Backspaces, then text to type. The first `sentinel` characters of `before`
 * are padding that was never sent (it gives Backspace on an empty field
 * something to delete).
 *
 * The remote caret always sits at the end of what was sent, so an edit at
 * position k is replayed as Backspaces back to k and then the new tail —
 * retyping any unchanged text after the edit (a suggestion tapped on an
 * earlier word). An edit that falls inside the padding (the caret got there,
 * e.g. an iOS spacebar-drag) touches no sent text: it acts at the remote
 * caret, with a deleted padding character standing for one Backspace.
 */
export function diffText(before: string, after: string, sentinel = 0): { deleted: number; inserted: string } {
  let p = 0;
  const n = Math.min(before.length, after.length);
  while (p < n && before[p] === after[p]) p++;
  if (p >= sentinel) return { deleted: before.length - p, inserted: after.slice(p) };
  // The edit starts in the padding: find where it ends with a common suffix.
  let q = 0;
  while (q < n - p && before[before.length - 1 - q] === after[after.length - 1 - q]) q++;
  const editEnd = before.length - q;
  const paddingDeleted = Math.min(sentinel, editEnd) - p;
  if (editEnd <= sentinel) return { deleted: paddingDeleted, inserted: after.slice(p, after.length - q) };
  // It reaches sent text too: delete all of that and type the rest again.
  return { deleted: paddingDeleted + before.length - sentinel, inserted: after.slice(p) };
}

export interface VncTouchViewerProps {
  wsUrl: string;
  backend?: VncBackend;
}

export function VncTouchViewer({ wsUrl, backend = noVncBackend }: VncTouchViewerProps) {
  const screenRef = useRef<HTMLDivElement>(null);
  const kbdRef = useRef<HTMLTextAreaElement>(null);
  const sessionRef = useRef<VncSession | null>(null);
  const holdTimer = useRef<number | null>(null);
  const kbdValue = useRef(SENTINEL);
  const composing = useRef(false);

  const [toolbar, setToolbar] = useState<ToolbarState>(() => loadToolbarState());
  const [status, setStatus] = useState<Status>('connecting');
  const [attempt, setAttempt] = useState(0);
  const [, setTick] = useState(0);
  const [kbdOpen, setKbdOpen] = useState(false);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState('');
  /** Latest text from the remote: our x11vnc runs without -noprimary, so
   *  this is whatever was last copied (CLIPBOARD) OR selected (PRIMARY). */
  const [remoteClip, setRemoteClip] = useState<string | null>(null);
  /** Remote text arrived since the last Copy (shown on the button). */
  const [clipFresh, setClipFresh] = useState(false);
  const [copyOpen, setCopyOpen] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const vp = useVisualViewport(true);

  const frameRect = useCallback((): FrameRect | null => {
    const el = sessionRef.current?.frame();
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  }, []);

  const controller = useMemo(() => new TouchInputController(frameRect, toolbar.mode), []);

  // Re-render (cursor position, modifier lights) at most once a frame.
  useEffect(() => {
    let raf = 0;
    controller.onChange = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        setTick((n) => n + 1);
      });
    };
    controller.onDragStart = () => {
      try {
        navigator.vibrate?.(12);
      } catch {
        // Not supported (iOS) — the cursor's drag style is the feedback.
      }
      setTick((n) => n + 1);
    };
    const onResize = () => setTick((n) => n + 1);
    window.addEventListener('resize', onResize);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', onResize);
    };
  }, [controller]);

  useEffect(() => {
    saveToolbarState(toolbar);
    controller.setMode(toolbar.mode);
  }, [toolbar, controller]);

  // Connect (and reconnect on `attempt`).
  useEffect(() => {
    const target = screenRef.current;
    if (!target) return;
    let cancelled = false;
    let session: VncSession | null = null;
    setStatus('connecting');
    backend
      .connect(target, wsUrl, {
        onConnect: () => {
          if (cancelled) return;
          setStatus('connected');
          setTick((n) => n + 1);
        },
        onClipboard: (text) => {
          if (cancelled || !text) return;
          // No toast: x11vnc also sends every PRIMARY selection, so this
          // fires on each highlight or drag. The Copy button marks it instead.
          setRemoteClip(text);
          setClipFresh(true);
        },
        onDisconnect: () => {
          if (cancelled) return;
          // Forget held buttons and click modifiers, so none of them carry
          // over into the next connection.
          controller.reset();
          setStatus('disconnected');
        },
      })
      .then((s) => {
        if (cancelled) {
          s.disconnect();
          return;
        }
        session = s;
        sessionRef.current = s;
        controller.attach(s);
      })
      .catch(() => {
        if (!cancelled) setStatus('disconnected');
      });
    return () => {
      cancelled = true;
      controller.reset();
      controller.attach(null);
      sessionRef.current = null;
      session?.disconnect();
      target.replaceChildren();
    };
  }, [wsUrl, backend, controller, attempt]);

  const flash = useCallback((msg: string) => {
    setNotice(msg);
    window.setTimeout(() => setNotice((m) => (m === msg ? null : m)), 2200);
  }, []);

  /* ---------- pointer layer ---------- */

  const clearHold = () => {
    if (holdTimer.current !== null) {
      window.clearTimeout(holdTimer.current);
      holdTimer.current = null;
    }
  };

  const sample = (e: PointerEvent) => ({ id: e.pointerId, x: e.clientX, y: e.clientY, t: performance.now() });

  const onPointerDown = (e: JSX.TargetedPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    // Capture mouse pointers too: a press that ends over the floating bar
    // must still deliver its release here.
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Synthetic pointers can't be captured; harmless.
    }
    if (e.pointerType === 'mouse') {
      controller.mouse(e.clientX, e.clientY, e.buttons, heldModifiers(e));
      return;
    }
    controller.pointerDown(sample(e), heldModifiers(e));
    clearHold();
    holdTimer.current = window.setTimeout(() => {
      holdTimer.current = null;
      controller.poll(performance.now());
    }, controller.gestures.holdMs + 15);
  };

  const onPointerMove = (e: JSX.TargetedPointerEvent<HTMLDivElement>) => {
    if (e.pointerType === 'mouse') {
      // `buttons` is authoritative: chorded presses and releases arrive as
      // pointermove, and a release outside the screen shows up here as 0.
      controller.mouse(e.clientX, e.clientY, e.buttons, heldModifiers(e));
      return;
    }
    controller.pointerMove(sample(e), heldModifiers(e));
  };

  const onPointerUp = (e: JSX.TargetedPointerEvent<HTMLDivElement>) => {
    if (e.pointerType === 'mouse') {
      controller.mouse(e.clientX, e.clientY, e.buttons, heldModifiers(e));
      return;
    }
    clearHold();
    controller.pointerUp(sample(e), heldModifiers(e));
  };

  const onPointerCancel = (e: JSX.TargetedPointerEvent<HTMLDivElement>) => {
    clearHold();
    if (e.pointerType === 'mouse') {
      controller.reset();
      return;
    }
    controller.pointerCancel(sample(e));
  };

  const wheelAcc = useRef({ x: 0, y: 0 });
  const onWheel = (e: JSX.TargetedWheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    // Lines → ~40px, pages → a screenful; one notch per 50px.
    const unit = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? 800 : 1;
    wheelAcc.current.x += e.deltaX * unit;
    wheelAcc.current.y += e.deltaY * unit;
    const nx = Math.trunc(wheelAcc.current.x / 50);
    const ny = Math.trunc(wheelAcc.current.y / 50);
    wheelAcc.current.x -= nx * 50;
    wheelAcc.current.y -= ny * 50;
    if (nx || ny) controller.scroll(nx, ny);
  };

  /* ---------- keyboard ---------- */

  const handleKeyDown = useCallback((e: KeyboardEvent) => {
    if (e.isComposing || e.keyCode === 229 || e.key === 'Unidentified' || e.key === 'Process') return;
    if (e.key === 'Control' || e.key === 'Shift' || e.key === 'Alt' || e.key === 'Meta') return;
    if (controller.tapNamed(e.key, heldModifiers(e))) {
      e.preventDefault();
      return;
    }
    if ([...e.key].length === 1) {
      // Shift is already folded into `key`; Ctrl/Alt are dropped when they
      // only composed the character (AltGr, macOS Option).
      controller.typeText(e.key, printableKeyModifiers({
        key: e.key,
        code: e.code,
        ctrlKey: e.ctrlKey,
        altKey: e.altKey,
        metaKey: e.metaKey,
        shiftKey: e.shiftKey,
        altGraph: typeof e.getModifierState === 'function' && e.getModifierState('AltGraph'),
      }));
      e.preventDefault();
    }
  }, [controller]);

  // A physical keyboard (tablet case, or a desktop that chose this viewer)
  // types into the remote screen without opening anything first.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t === kbdRef.current || t.closest('input, textarea, select, [contenteditable="true"]'))) return;
      if (status !== 'connected') return;
      handleKeyDown(e);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [handleKeyDown, status]);

  const resetKbd = () => {
    const ta = kbdRef.current;
    if (!ta) return;
    ta.value = SENTINEL;
    kbdValue.current = SENTINEL;
    ta.setSelectionRange(SENTINEL.length, SENTINEL.length);
  };

  // Soft keyboards (Android especially) report keys as keyCode 229 and only
  // say what happened through the field's value — so diff it.
  const onKbdInput = () => {
    const ta = kbdRef.current;
    if (!ta) return;
    const { deleted, inserted } = diffText(kbdValue.current, ta.value, SENTINEL.length);
    kbdValue.current = ta.value;
    for (let i = 0; i < deleted; i++) controller.tapNamed('Backspace');
    if (inserted) controller.typeText(inserted);
    // Restore the padding whenever an edit ate into it, so the next diff
    // knows exactly which characters were sent.
    if (!composing.current && (!ta.value.startsWith(SENTINEL) || ta.value.length > 64 || inserted.includes('\n'))) {
      resetKbd();
    }
  };

  // Keep the hidden input's caret at the end, where the remote caret is: an
  // iOS spacebar-drag or a tap can move it, and an edit made there would no
  // longer line up with what the remote has. Not during composition, which
  // owns the selection.
  useEffect(() => {
    const ta = kbdRef.current;
    if (!ta) return;
    const pin = () => {
      if (composing.current || document.activeElement !== ta) return;
      const n = ta.value.length;
      if (ta.selectionStart !== n || ta.selectionEnd !== n) ta.setSelectionRange(n, n);
    };
    document.addEventListener('selectionchange', pin);
    ta.addEventListener('beforeinput', pin);
    return () => {
      document.removeEventListener('selectionchange', pin);
      ta.removeEventListener('beforeinput', pin);
    };
  }, []);

  const toggleKeyboard = () => {
    const ta = kbdRef.current;
    if (!ta) return;
    if (document.activeElement === ta) {
      ta.blur();
      return;
    }
    resetKbd();
    // Must run synchronously inside the tap for iOS Safari to raise the
    // keyboard; the textarea is on-screen (transparent), never display:none.
    ta.focus({ preventScroll: true });
  };

  /* ---------- clipboard ---------- */

  const sendClipboard = (text: string) => {
    const s = sessionRef.current;
    if (!s || !text) return;
    if (!fitsRemoteClipboard(text)) {
      // Would arrive with '?' in place of ’ “ — € …: offer typing instead.
      setPasteText(text);
      setPasteOpen(true);
      return;
    }
    s.pasteClipboard(text);
    flash(`Sent ${[...text].length} chars to the remote clipboard`);
  };

  const typeIt = (text: string) => {
    controller.typeText(text);
    flash(`Typed ${[...text].length} chars`);
  };

  const onPaste = async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        sendClipboard(text);
        return;
      }
    } catch {
      // No permission / no API (plain http, older WebViews): ask instead.
    }
    setPasteText('');
    setCopyOpen(false);
    setPasteOpen(true);
  };
  const pasteFits = fitsRemoteClipboard(pasteText);

  /** Remote clipboard → this device. writeText runs inside the tap (Safari
   *  requires the user gesture); where it is refused, show the text to copy
   *  by hand. */
  const onCopy = () => {
    const text = remoteClip;
    if (!text) return;
    const done = () => {
      setClipFresh(false);
      flash(`Copied ${clipPreview(text)} to this device`);
    };
    const fallback = () => {
      setClipFresh(false);
      setPasteOpen(false);
      setCopyOpen(true);
    };
    try {
      const write = navigator.clipboard?.writeText(text);
      if (!write) fallback();
      else write.then(done, fallback);
    } catch {
      fallback();
    }
  };

  /* ---------- bar ---------- */

  const setMode = (mode: GestureMode) => setToolbar((t) => ({ ...t, mode }));
  const setCollapsed = (collapsed: boolean) => setToolbar((t) => ({ ...t, collapsed }));
  const openClassic = () => {
    setVncViewerPref('classic');
    window.location.replace(classicVncUrl());
  };

  const mods = controller.modifiers.snapshot();
  const anyMod = MODIFIERS.some((m) => mods[m] !== 'off');
  const cursor = status === 'connected' && toolbar.mode === 'trackpad' ? controller.cursorClient() : null;
  const bottomInset = vp?.bottom ?? 0;

  // Keep the hidden textarea's focus state in sync with the bar button.
  const keepBarTap = (e: Event) => e.preventDefault();

  return (
    <div class="vt-root" data-mode={toolbar.mode}>
      <div class="vt-screen" ref={screenRef} />
      <div
        class="vt-touch"
        data-testid="vt-touch"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onWheel={onWheel}
        onContextMenu={(e) => e.preventDefault()}
      />
      {cursor && (
        <div
          class={`vt-cursor ${controller.gestures.dragging ? 'is-dragging' : ''}`}
          style={{ transform: `translate(${cursor.x}px, ${cursor.y}px)` }}
          aria-hidden="true"
        >
          <svg width="20" height="24" viewBox="0 0 20 24">
            <path d="M1 1 L1 19 L6 14.5 L9.5 22 L13 20.5 L9.5 13 L16 13 Z" />
          </svg>
        </div>
      )}

      <textarea
        ref={kbdRef}
        class="vt-kbd"
        aria-label="Keyboard input for the remote desktop"
        autocomplete="off"
        autocorrect="off"
        autocapitalize="off"
        spellcheck={false}
        inputMode="text"
        onKeyDown={(e) => handleKeyDown(e)}
        onInput={onKbdInput}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; onKbdInput(); }}
        onFocus={() => setKbdOpen(true)}
        onBlur={() => setKbdOpen(false)}
      />

      {status !== 'connected' && (
        <div class="vt-status" role="status">
          {status === 'connecting' ? (
            <span>Connecting to the workspace desktop…</span>
          ) : (
            <>
              <span>Disconnected from the workspace desktop.</span>
              <div class="vt-status-actions">
                <button type="button" class="vt-btn vt-btn-primary" onClick={() => setAttempt((n) => n + 1)}>
                  Reconnect
                </button>
                <button type="button" class="vt-btn" onClick={openClassic}>
                  Classic viewer
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {notice && <div class="vt-notice" role="status">{notice}</div>}

      {pasteOpen && (
        <div class="vt-sheet" role="dialog" aria-label="Send text to the remote desktop">
          <textarea
            class="vt-sheet-text"
            aria-label="Text to send"
            value={pasteText}
            placeholder="Paste or type text here"
            onInput={(e) => setPasteText((e.target as HTMLTextAreaElement).value)}
            autoFocus
          />
          {!pasteFits && (
            <p class="vt-sheet-warn" role="note">
              The remote clipboard can’t carry some of these characters (curly quotes, dashes, €, emoji)
              and would turn them into “?”. Type it instead: it sends each character as a keystroke.
            </p>
          )}
          <div class="vt-sheet-actions">
            <button type="button" class="vt-btn" onClick={() => setPasteOpen(false)}>Cancel</button>
            <button
              type="button"
              class={`vt-btn ${pasteFits ? '' : 'vt-btn-primary'}`}
              disabled={!pasteText}
              onClick={() => { typeIt(pasteText); setPasteOpen(false); }}
            >
              Type it
            </button>
            {pasteFits && (
              <button
                type="button"
                class="vt-btn vt-btn-primary"
                disabled={!pasteText}
                onClick={() => { sendClipboard(pasteText); setPasteOpen(false); }}
              >
                Send to clipboard
              </button>
            )}
          </div>
        </div>
      )}

      {copyOpen && remoteClip !== null && (
        <div class="vt-sheet" role="dialog" aria-label="Remote clipboard">
          <textarea
            class="vt-sheet-text"
            aria-label="Remote clipboard text"
            value={remoteClip}
            readOnly
            autoFocus
            onFocus={(e) => (e.target as HTMLTextAreaElement).select()}
          />
          <p class="vt-sheet-warn" role="note">
            This browser won’t let the page write to your clipboard. Select the text above and copy it.
          </p>
          <div class="vt-sheet-actions">
            <button type="button" class="vt-btn vt-btn-primary" onClick={() => setCopyOpen(false)}>Done</button>
          </div>
        </div>
      )}

      <div
        class={`vt-bar ${toolbar.collapsed ? 'is-collapsed' : ''}`}
        style={{ bottom: `calc(${bottomInset}px + env(safe-area-inset-bottom, 0px) + 10px)` }}
        role="toolbar"
        aria-label="Remote desktop controls"
        onMouseDown={keepBarTap}
      >
        {toolbar.collapsed ? (
          <button
            type="button"
            class={`vt-btn vt-fab ${anyMod ? 'has-mods' : ''}`}
            onClick={() => setCollapsed(false)}
            aria-expanded={false}
            aria-label="Show controls"
            title="Show controls"
          >
            ⌘
          </button>
        ) : (
          <>
            <div class="vt-row">
              <button
                type="button"
                class={`vt-btn ${kbdOpen ? 'is-on' : ''}`}
                aria-pressed={kbdOpen}
                onClick={toggleKeyboard}
                title="Show or hide the on-screen keyboard"
                aria-label="Keyboard"
              >
                ⌨<span class="vt-wide-only"> Keyboard</span>
              </button>
              <div class="vt-seg" role="group" aria-label="Touch mode">
                <button
                  type="button"
                  class={`vt-btn ${toolbar.mode === 'trackpad' ? 'is-on' : ''}`}
                  aria-pressed={toolbar.mode === 'trackpad'}
                  onClick={() => setMode('trackpad')}
                  title="Trackpad: drag to move the cursor, tap to click"
                >
                  Trackpad
                </button>
                <button
                  type="button"
                  class={`vt-btn ${toolbar.mode === 'direct' ? 'is-on' : ''}`}
                  aria-pressed={toolbar.mode === 'direct'}
                  onClick={() => setMode('direct')}
                  title="Direct: tap where you want to click"
                >
                  Direct
                </button>
              </div>
              <button type="button" class="vt-btn" onClick={() => void onPaste()} title="Send your clipboard to the remote clipboard">
                Paste
              </button>
              <button
                type="button"
                class={`vt-btn ${clipFresh ? 'has-new' : ''}`}
                onClick={onCopy}
                disabled={!remoteClip}
                aria-label={`Copy from remote (latest copy or selection)${clipFresh ? ', new text' : ''}`}
                title={remoteClip
                  ? 'Copy the latest text copied or selected on the remote desktop to this device'
                  : 'Copy or select text on the remote desktop first'}
              >
                Copy
              </button>
              <button type="button" class="vt-btn" onClick={openClassic} title="Open the classic noVNC viewer">
                Classic
              </button>
              <button
                type="button"
                class="vt-btn vt-collapse"
                onClick={() => setCollapsed(true)}
                aria-expanded={true}
                aria-label="Hide controls"
                title="Hide controls"
              >
                ▾
              </button>
            </div>
            <div class="vt-row vt-keys">
              <span class="vt-group" role="group" aria-label="Modifier keys">
                {MODIFIERS.map((m) => (
                  <ModButton key={m} mod={m} state={mods[m]} onTap={() => controller.tapModifier(m)} />
                ))}
              </span>
              <span class="vt-group" role="group" aria-label="Keys">
                {KEY_BUTTONS.map((k) => (
                  <button
                    key={k.key}
                    type="button"
                    class="vt-btn vt-key"
                    aria-label={k.aria}
                    onClick={() => controller.tapNamed(k.key)}
                  >
                    {k.label}
                  </button>
                ))}
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function ModButton({ mod, state, onTap }: { mod: Modifier; state: ModifierState; onTap: () => void }) {
  const label = MOD_LABEL[mod];
  return (
    <button
      type="button"
      class={`vt-btn vt-mod is-${state}`}
      aria-pressed={state !== 'off'}
      aria-label={`${label}${state === 'locked' ? ' (locked)' : state === 'once' ? ' (next key)' : ''}`}
      title={`${label}: tap for the next key, tap again to lock`}
      onClick={onTap}
    >
      {label}
    </button>
  );
}

/** The /vnc-touch page. */
export function VncTouchPage() {
  useEffect(() => {
    document.title = 'Desktop · kube-coder';
  }, []);
  const wsUrl = useMemo(() => vncWebSocketUrl(window.location), []);
  return <VncTouchViewer wsUrl={wsUrl} />;
}
