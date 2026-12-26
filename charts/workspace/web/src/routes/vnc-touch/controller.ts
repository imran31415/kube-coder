/**
 * Turns gesture actions, touch-bar keys and typed text into VNC pointer and
 * key events (#1113). DOM-free apart from the frame rectangle it is handed,
 * so tests drive it with a fake session.
 */
import { GestureMachine, type GestureAction, type GestureMode, type MouseButton, type PointerSample } from './gestures';
import { BUTTON_MASK, type VncSession } from './backend';
import { keysymForChar, namedKey, type KeySpec } from './keysyms';
import { MODIFIER_KEYS, ModifierLatch, type Modifier } from './modifiers';

/** Where the remote screen sits on the page, client CSS px. */
export interface FrameRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface ControllerOptions {
  /** Cursor speed in trackpad mode: remote px moved per finger px, relative
   *  to the displayed (scaled) screen. */
  trackpadGain?: number;
}

const BUTTON_BIT: Record<MouseButton, number> = {
  left: BUTTON_MASK.left,
  middle: BUTTON_MASK.middle,
  right: BUTTON_MASK.right,
};

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

const insideRect = (r: FrameRect, x: number, y: number) =>
  x >= r.left && x < r.left + r.width && y >= r.top && y < r.top + r.height;

/** A letterbox touch and a screen touch landing this close together are one
 *  two-finger gesture (either can land first). Longer apart, the letterbox
 *  one is a resting thumb and stays ignored. */
const PAIR_MS = 150;

export class TouchInputController {
  readonly gestures: GestureMachine;
  readonly modifiers = new ModifierLatch();
  /** Cursor position as a fraction of the frame, so a rotation keeps it on
   *  the same spot of the remote screen. */
  private fx = 0.5;
  private fy = 0.5;
  private mask = 0;
  /** Modifiers held down for the click in progress, released on its up. */
  private clickMods: Modifier[] = [];
  /** Physical-keyboard modifiers held during the current touch (iPad with a
   *  keyboard), applied to the click a gesture produces. */
  private touchMods: Modifier[] = [];
  /** Touches that started on the letterbox in Direct mode, by id, with their
   *  latest sample. Not handed to the gesture machine — so alone they click
   *  nothing — unless a touch on the screen joins them within `PAIR_MS`. */
  private letterbox = new Map<number, PointerSample>();
  /** Mouse buttons (RFB bits) pressed on the letterbox, ignored until their
   *  release. */
  private ignoredButtons = 0;
  private gain: number;
  private session: VncSession | null = null;
  private rect: () => FrameRect | null;
  /** Called after anything that changes the cursor or modifier display. */
  onChange: () => void = () => {};
  /** Called when press-and-hold grabs the left button (for haptics). */
  onDragStart: () => void = () => {};

  constructor(rect: () => FrameRect | null, mode: GestureMode = 'trackpad', opts: ControllerOptions = {}) {
    this.rect = rect;
    this.gestures = new GestureMachine(mode);
    this.gestures.onScreen = (pt) => this.onScreen(pt.x, pt.y);
    this.gain = opts.trackpadGain ?? 1.4;
  }

  attach(session: VncSession | null): void {
    this.session = session;
  }

  get mode(): GestureMode {
    return this.gestures.mode;
  }

  setMode(mode: GestureMode): void {
    this.apply(this.gestures.setMode(mode));
  }

  /** The cursor in client px, or null before the frame has a size. */
  cursorClient(): { x: number; y: number } | null {
    const r = this.rect();
    if (!r || !r.width || !r.height) return null;
    return { x: r.left + this.fx * r.width, y: r.top + this.fy * r.height };
  }

  /* ---------- touch input ---------- */

  /** `mods`: physical-keyboard modifiers held with the touch. */
  pointerDown(p: PointerSample, mods: Modifier[] = []): void {
    // Direct mode clicks where the finger is, so a touch that STARTS a
    // gesture on the black letterbox means nothing: the clamp would click
    // the nearest edge (a portrait phone's bottom bar sits right on the
    // remote taskbar). A finger joining a gesture is different: two-finger
    // taps and scrolls act at the centroid (or at a finger on the screen) and
    // never click under the letterbox finger, so it always goes to the
    // gesture machine. Trackpad mode clicks at the cursor: touches anywhere.
    if (this.mode === 'direct' && this.gestures.idle) {
      if (!this.onScreen(p.x, p.y)) {
        this.letterbox.set(p.id, p);
        return;
      }
      // A letterbox finger that landed just before this one: the first half
      // of a two-finger tap or scroll.
      for (const [id, q] of this.letterbox) {
        if (p.t - q.t <= PAIR_MS) {
          this.letterbox.delete(id);
          this.apply(this.gestures.down(q));
          break;
        }
      }
    }
    this.touchMods = mods;
    this.apply(this.gestures.down(p));
  }
  pointerMove(p: PointerSample, mods: Modifier[] = this.touchMods): void {
    const q = this.letterbox.get(p.id);
    if (q) {
      // Keep the landing time (pairing is about landing together), track
      // the position.
      this.letterbox.set(p.id, { ...p, t: q.t });
      return;
    }
    this.touchMods = mods;
    this.apply(this.gestures.move(p));
  }
  pointerUp(p: PointerSample, mods: Modifier[] = this.touchMods): void {
    if (this.letterbox.delete(p.id)) return;
    this.touchMods = mods;
    this.apply(this.gestures.up(p));
  }
  pointerCancel(p: PointerSample): void {
    if (this.letterbox.delete(p.id)) return;
    // Only the contact driving the gesture can hold anything on the remote;
    // a stray finger's cancel (an ignored second finger, palm rejection)
    // must not drop a drag in progress.
    const owned = this.gestures.owns(p.id);
    this.apply(this.gestures.cancel(p));
    if (owned) this.releaseAll();
  }
  poll(t: number): void {
    this.apply(this.gestures.poll(t));
  }

  /**
   * Drop all in-flight input: the gesture, any held button and the modifiers
   * held for a click. Used on disconnect, cancel and mode changes, so nothing
   * stays pressed — on the remote, or in this object across a reconnect.
   */
  reset(): void {
    this.apply(this.gestures.reset());
    this.releaseAll();
  }

  private releaseAll(): void {
    if (this.mask !== 0) {
      this.mask = 0;
      this.sendPointer();
    }
    if (this.clickMods.length) {
      this.pressMods(this.clickMods, false);
      this.clickMods = [];
    }
    this.touchMods = [];
    this.letterbox.clear();
    this.ignoredButtons = 0;
    this.onChange();
  }

  apply(actions: GestureAction[]): void {
    for (const a of actions) {
      switch (a.type) {
        case 'move': {
          const r = this.rect();
          if (!r || !r.width || !r.height) break;
          this.fx = clamp01(this.fx + (a.dx * this.gain) / r.width);
          this.fy = clamp01(this.fy + (a.dy * this.gain) / r.height);
          this.sendPointer();
          break;
        }
        case 'moveTo':
          this.moveToClient(a.x, a.y);
          break;
        case 'down':
          this.buttonDown(a.button);
          break;
        case 'up':
          this.buttonUp(a.button);
          break;
        case 'scroll':
          this.scroll(a.dx, a.dy);
          break;
        case 'dragStart':
          this.onDragStart();
          break;
      }
    }
    if (actions.length) this.onChange();
  }

  /** True when a client point is on the remote screen (or before the
   *  screen has a size, when nothing can be judged). */
  private onScreen(x: number, y: number): boolean {
    const r = this.rect();
    if (!r || !r.width || !r.height) return true;
    return insideRect(r, x, y);
  }

  /* ---------- mouse (fine pointer) passthrough ---------- */

  moveToClient(x: number, y: number): void {
    const r = this.rect();
    if (!r || !r.width || !r.height) return;
    this.fx = clamp01((x - r.left) / r.width);
    this.fy = clamp01((y - r.top) / r.height);
    this.sendPointer();
  }

  /** `extra`: physical-keyboard modifiers to hold for this click. */
  buttonDown(button: MouseButton, extra: Modifier[] = this.touchMods): void {
    this.setMask(this.mask | BUTTON_BIT[button], extra);
  }

  buttonUp(button: MouseButton): void {
    this.setMask(this.mask & ~BUTTON_BIT[button]);
  }

  /**
   * A mouse (fine pointer) event: move there and make the button state match
   * `PointerEvent.buttons`. Rebuilding the mask from `buttons` on every event
   * — rather than tracking down/up pairs — means a release that happened over
   * the toolbar, or a chorded press reported as a move, can never leave a
   * button stuck down on the remote.
   */
  mouse(x: number, y: number, domButtons: number, mods: Modifier[] = []): void {
    // DOM: 1 left, 2 right, 4 middle. RFB: 1 left, 2 middle, 4 right.
    const pressed = (domButtons & 1 ? BUTTON_MASK.left : 0)
      | (domButtons & 2 ? BUTTON_MASK.right : 0)
      | (domButtons & 4 ? BUTTON_MASK.middle : 0);
    const r = this.rect();
    const sized = !!(r && r.width && r.height);
    const inside = sized && insideRect(r!, x, y);
    // A button pressed on the letterbox stays ignored until it is released.
    this.ignoredButtons &= pressed;
    let mask = pressed & ~this.ignoredButtons;
    if (this.mask === 0 && mask !== 0 && sized && !inside) {
      this.ignoredButtons |= mask;
      mask = 0;
    }
    // Off the screen with nothing held: no hover — a clamped move would
    // still reach the edge (and an auto-hiding panel there).
    if (sized && !inside && mask === 0 && this.mask === 0) return;
    if (sized) {
      this.fx = clamp01((x - r!.left) / r!.width);
      this.fy = clamp01((y - r!.top) / r!.height);
    }
    if (mask === this.mask) this.sendPointer();
    else this.setMask(mask, mods);
  }

  /** Change the held buttons, pressing the click's modifiers on the first
   *  button down and releasing them after the last button up. */
  private setMask(mask: number, extra: Modifier[] = []): void {
    const was = this.mask;
    if (was === 0 && mask !== 0) {
      this.clickMods = [...new Set([...this.modifiers.consume(), ...extra])];
      this.pressMods(this.clickMods, true);
    }
    this.mask = mask;
    this.sendPointer();
    if (was !== 0 && mask === 0 && this.clickMods.length) {
      this.pressMods(this.clickMods, false);
      this.clickMods = [];
    }
    if ((was === 0) !== (mask === 0)) this.onChange();
  }

  /** Wheel notches; dy > 0 scrolls down, dx > 0 right. */
  scroll(dx: number, dy: number): void {
    const one = (bit: number, n: number) => {
      for (let i = 0; i < n; i++) {
        this.sendPointer(this.mask | bit);
        this.sendPointer(this.mask);
      }
    };
    one(dy > 0 ? BUTTON_MASK.wheelDown : BUTTON_MASK.wheelUp, Math.abs(dy));
    one(dx > 0 ? BUTTON_MASK.wheelRight : BUTTON_MASK.wheelLeft, Math.abs(dx));
  }

  /* ---------- keys ---------- */

  /** Tap a key, wrapped in whatever modifiers the bar has armed. */
  tapKey(spec: KeySpec, extra: Modifier[] = []): void {
    const mods = [...new Set([...this.modifiers.consume(), ...extra])];
    this.pressMods(mods, true);
    this.session?.key(spec.keysym, spec.code, true);
    this.session?.key(spec.keysym, spec.code, false);
    this.pressMods(mods, false);
    this.onChange();
  }

  /** Tap a key by its `KeyboardEvent.key` name (Escape, ArrowUp, …). */
  tapNamed(key: string, extra: Modifier[] = []): boolean {
    const spec = namedKey(key);
    if (!spec) return false;
    this.tapKey(spec, extra);
    return true;
  }

  /** Type text one character at a time. Line breaks are one Return each,
   *  whatever the source used (CRLF from Windows clipboards, lone CR). */
  typeText(text: string, extra: Modifier[] = []): void {
    for (const ch of text.replace(/\r\n?/g, '\n')) {
      const keysym = keysymForChar(ch);
      if (keysym !== null) this.tapKey({ keysym, code: '' }, extra);
    }
  }

  tapModifier(mod: Modifier): void {
    this.modifiers.tap(mod);
    this.onChange();
  }

  private pressMods(mods: Modifier[], down: boolean): void {
    const order = down ? mods : [...mods].reverse();
    for (const m of order) {
      const k = MODIFIER_KEYS[m];
      this.session?.key(k.keysym, k.code, down);
    }
  }

  private sendPointer(mask = this.mask): void {
    const r = this.rect();
    if (!r || !this.session) return;
    // Keep the last pixel in range: fx = 1 would address one past the edge.
    const x = Math.min(this.fx * r.width, Math.max(0, r.width - 1));
    const y = Math.min(this.fy * r.height, Math.max(0, r.height - 1));
    this.session.pointer(x, y, mask);
  }
}
