/**
 * The seam between the touch overlay and a VNC client library (#1113).
 *
 * The overlay (gestures, cursor, touch bar) only talks to `VncSession`, so a
 * different client — e.g. KasmVNC's, if #1114 swaps the server — can be
 * dropped in by writing another `VncBackend`. Today the only one is noVNC's
 * RFB client (MPL-2.0, pinned in package.json; see docs/SUPPLY_CHAIN.md).
 */

/** Pointer button bits as the RFB protocol numbers them. */
export const BUTTON_MASK = {
  left: 1,
  middle: 2,
  right: 4,
  wheelUp: 8,
  wheelDown: 16,
  wheelLeft: 32,
  wheelRight: 64,
} as const;

export interface VncSession {
  /**
   * Send a pointer state. `x`/`y` are CSS px relative to the top-left of
   * `frame()` as currently laid out (the client maps them to framebuffer
   * pixels through its own scaling).
   */
  pointer(x: number, y: number, mask: number): void;
  key(keysym: number, code: string, down: boolean): void;
  /** Put text on the remote clipboard. */
  pasteClipboard(text: string): void;
  /** The element the remote screen is drawn into. */
  frame(): HTMLElement | null;
  disconnect(): void;
}

export interface VncSessionEvents {
  onConnect(): void;
  /** `clean` is false when the connection dropped or never came up. */
  onDisconnect(clean: boolean): void;
  /** Text the remote side put on its clipboard. */
  onClipboard?(text: string): void;
}

export interface VncBackend {
  connect(target: HTMLElement, wsUrl: string, events: VncSessionEvents): Promise<VncSession>;
}

/**
 * The private RFB members the overlay relies on. noVNC has no public pointer
 * API (its own UI feeds the canvas mouse events), so the overlay calls
 * `_sendMouse`, which takes canvas-relative CSS px exactly like
 * `VncSession.pointer`. A test pins this against the installed noVNC so a
 * version bump that renames it fails CI rather than the viewer.
 */
export interface RfbPrivate {
  _sendMouse(x: number, y: number, mask: number): void;
  _canvas?: HTMLCanvasElement;
}

/** noVNC's RFB client. Loaded lazily so it stays out of the main bundle. */
export const noVncBackend: VncBackend = {
  async connect(target, wsUrl, events) {
    const { default: RFB } = await import('@novnc/novnc');
    const rfb = new RFB(target, wsUrl, { shared: true });
    // Scale the remote desktop to fit the phone, never scroll a clipped one.
    rfb.scaleViewport = true;
    rfb.clipViewport = false;
    rfb.resizeSession = false;
    // The overlay owns input and focus; RFB must not grab the canvas focus
    // (that would steal it from the soft-keyboard textarea).
    rfb.focusOnClick = false;
    rfb.showDotCursor = false;
    // Letterbox in black, not noVNC's default grey.
    rfb.background = '#000';
    rfb.addEventListener('connect', () => events.onConnect());
    rfb.addEventListener('disconnect', (e: CustomEvent<{ clean: boolean }>) =>
      events.onDisconnect(Boolean(e.detail?.clean)),
    );
    rfb.addEventListener('clipboard', (e: CustomEvent<{ text: string }>) =>
      events.onClipboard?.(e.detail?.text ?? ''),
    );
    const priv = rfb as unknown as RfbPrivate;
    return {
      pointer: (x, y, mask) => priv._sendMouse(Math.round(x), Math.round(y), mask),
      key: (keysym, code, down) => rfb.sendKey(keysym, code, down),
      pasteClipboard: (text) => rfb.clipboardPasteFrom(text),
      frame: () => priv._canvas ?? target.querySelector('canvas'),
      disconnect: () => {
        try {
          rfb.disconnect();
        } catch {
          // Already closed.
        }
      },
    };
  },
};
