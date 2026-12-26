/**
 * Touch gesture state machine for the touch VNC viewer (#1113).
 *
 * Pure: it takes pointer samples with explicit timestamps and returns the
 * pointer actions they mean. No DOM, no timers, no VNC. The viewer feeds it
 * PointerEvents and calls `poll()` from a timer so a press-and-hold can fire
 * while the finger is still; tests feed it synthetic samples directly.
 *
 * Two modes:
 *  - trackpad: the screen is a laptop trackpad. One-finger drag moves a local
 *    cursor by the finger's delta, so the thumb never covers what it points
 *    at. Tap clicks where the cursor is.
 *  - direct: the finger is the pointer. Tap clicks under the finger.
 *
 * In both modes: two-finger tap = right click, two-finger drag = scroll wheel,
 * press-and-hold (~300 ms without moving) then slide = left-button drag.
 */

export type GestureMode = 'trackpad' | 'direct';
export type MouseButton = 'left' | 'middle' | 'right';

export interface PointerSample {
  id: number;
  /** Client (viewport) coordinates, CSS px. */
  x: number;
  y: number;
  /** Milliseconds; any monotonic clock. */
  t: number;
}

export type GestureAction =
  /** Trackpad: move the cursor by this many client px. */
  | { type: 'move'; dx: number; dy: number }
  /** Direct: put the pointer at this client point. */
  | { type: 'moveTo'; x: number; y: number }
  | { type: 'down'; button: MouseButton }
  | { type: 'up'; button: MouseButton }
  /** Wheel notches. dy > 0 scrolls the content down, dx > 0 right. */
  | { type: 'scroll'; dx: number; dy: number }
  /** The hold threshold was reached and a drag began (for haptics/UI). */
  | { type: 'dragStart' };

export interface GestureOptions {
  /** Movement (px) below which a contact still counts as a tap/hold. */
  slop: number;
  /** Holding still this long starts a left-button drag; a contact that
   *  lifts sooner without moving is a tap. */
  holdMs: number;
  /** A two-finger contact released within this, unmoved, is a right click. */
  twoTapMs: number;
  /** Finger travel (px) per wheel notch during a two-finger scroll. */
  scrollStepPx: number;
}

export const DEFAULT_GESTURE_OPTIONS: GestureOptions = {
  slop: 10,
  holdMs: 300,
  twoTapMs: 400,
  scrollStepPx: 24,
};

interface Pt { x: number; y: number }

type State =
  | { kind: 'idle' }
  | {
      kind: 'one';
      id: number;
      start: Pt;
      last: Pt;
      startT: number;
      moved: boolean;
      dragging: boolean;
    }
  | {
      kind: 'two';
      pts: Map<number, Pt>;
      startCentroid: Pt;
      lastCentroid: Pt;
      startT: number;
      scrolling: boolean;
      accX: number;
      accY: number;
    }
  /** Fingers still down after a gesture ended; ignore them until all lift. */
  | { kind: 'drain'; ids: Set<number> };

const dist = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y);

function centroid(pts: Map<number, Pt>): Pt {
  let x = 0;
  let y = 0;
  for (const p of pts.values()) {
    x += p.x;
    y += p.y;
  }
  const n = pts.size || 1;
  return { x: x / n, y: y / n };
}

export class GestureMachine {
  mode: GestureMode;
  /** Direct mode: is this client point on the remote screen? Lets a
   *  two-finger tap whose centroid falls on the letterbox click at a finger
   *  that is on the screen instead. Unset: everywhere counts as on-screen. */
  onScreen?: (p: Pt) => boolean;
  private opts: GestureOptions;
  private state: State = { kind: 'idle' };

  constructor(mode: GestureMode = 'trackpad', opts: Partial<GestureOptions> = {}) {
    this.mode = mode;
    this.opts = { ...DEFAULT_GESTURE_OPTIONS, ...opts };
  }

  get holdMs(): number {
    return this.opts.holdMs;
  }

  /** True while a one-finger hold-and-slide drag holds the left button. */
  get dragging(): boolean {
    return this.state.kind === 'one' && this.state.dragging;
  }

  /** No contact is being tracked: the next touch would start a gesture. */
  get idle(): boolean {
    return this.state.kind === 'idle';
  }

  /** True when pointer `id` is part of the gesture in progress (not a
   *  finger that is being ignored, or one left over from an ended gesture). */
  owns(id: number): boolean {
    const s = this.state;
    if (s.kind === 'one') return s.id === id;
    if (s.kind === 'two') return s.pts.has(id);
    return false;
  }

  /** Abandon whatever is in flight, releasing a held button. */
  reset(): GestureAction[] {
    const out: GestureAction[] = [];
    if (this.state.kind === 'one' && this.state.dragging) out.push({ type: 'up', button: 'left' });
    this.state = { kind: 'idle' };
    return out;
  }

  setMode(mode: GestureMode): GestureAction[] {
    const out = this.reset();
    this.mode = mode;
    return out;
  }

  down(p: PointerSample): GestureAction[] {
    const s = this.state;
    if (s.kind === 'idle') {
      const pt = { x: p.x, y: p.y };
      this.state = { kind: 'one', id: p.id, start: pt, last: pt, startT: p.t, moved: false, dragging: false };
      return [];
    }
    if (s.kind === 'one') {
      if (s.dragging) {
        // A second finger during a drag is ignored; the drag owns the button.
        return [];
      }
      const pts = new Map<number, Pt>([[s.id, s.last], [p.id, { x: p.x, y: p.y }]]);
      const c = centroid(pts);
      this.state = {
        kind: 'two',
        pts,
        startCentroid: c,
        lastCentroid: c,
        // A right-click tap is timed from the second finger landing.
        startT: p.t,
        // A first finger that already travelled makes this a scroll, not a tap.
        scrolling: s.moved,
        accX: 0,
        accY: 0,
      };
      return [];
    }
    if (s.kind === 'two') {
      // Three fingers: not a gesture we map. Wait for everything to lift.
      this.state = { kind: 'drain', ids: new Set([...s.pts.keys(), p.id]) };
      return [];
    }
    s.ids.add(p.id);
    return [];
  }

  move(p: PointerSample): GestureAction[] {
    const s = this.state;
    const pt = { x: p.x, y: p.y };
    if (s.kind === 'one') {
      if (p.id !== s.id) return [];
      const out: GestureAction[] = [];
      if (!s.moved && !s.dragging) {
        // Resolve a hold that came due before this movement first.
        out.push(...this.poll(p.t));
      }
      const from = s.last;
      s.last = pt;
      if (!s.moved && dist(pt, s.start) > this.opts.slop) {
        s.moved = true;
      }
      if (!s.moved && !s.dragging) return out;
      if (this.mode === 'trackpad') {
        const dx = pt.x - from.x;
        const dy = pt.y - from.y;
        if (dx || dy) out.push({ type: 'move', dx, dy });
      } else {
        out.push({ type: 'moveTo', x: pt.x, y: pt.y });
      }
      return out;
    }
    if (s.kind === 'two') {
      if (!s.pts.has(p.id)) return [];
      s.pts.set(p.id, pt);
      const c = centroid(s.pts);
      const dx = c.x - s.lastCentroid.x;
      const dy = c.y - s.lastCentroid.y;
      s.lastCentroid = c;
      if (!s.scrolling && dist(c, s.startCentroid) > this.opts.slop) {
        s.scrolling = true;
        // Count the travel that crossed the slop, so the first notch isn't late.
        s.accX = c.x - s.startCentroid.x;
        s.accY = c.y - s.startCentroid.y;
      } else if (s.scrolling) {
        s.accX += dx;
        s.accY += dy;
      }
      if (!s.scrolling) return [];
      const step = this.opts.scrollStepPx;
      const nx = Math.trunc(s.accX / step);
      const ny = Math.trunc(s.accY / step);
      if (!nx && !ny) return [];
      s.accX -= nx * step;
      s.accY -= ny * step;
      // Natural scrolling: fingers moving up push the content up, i.e. the
      // view scrolls down — the same direction as a phone's own scrolling.
      return [{ type: 'scroll', dx: -nx, dy: -ny }];
    }
    return [];
  }

  up(p: PointerSample): GestureAction[] {
    const s = this.state;
    if (s.kind === 'one') {
      if (p.id !== s.id) return [];
      const out: GestureAction[] = [];
      if (!s.moved && !s.dragging) out.push(...this.poll(p.t));
      this.state = { kind: 'idle' };
      if (s.dragging) {
        out.push({ type: 'up', button: 'left' });
        return out;
      }
      if (!s.moved) {
        out.push(...this.click('left', s.start));
      }
      return out;
    }
    if (s.kind === 'two') {
      if (!s.pts.has(p.id)) return [];
      const out: GestureAction[] = [];
      if (!s.scrolling && p.t - s.startT <= this.opts.twoTapMs) {
        let at = s.startCentroid;
        const on = this.onScreen;
        if (this.mode === 'direct' && on && !on(at)) at = [...s.pts.values()].find((pt) => on(pt)) ?? at;
        out.push(...this.click('right', at));
      }
      const rest = new Set(s.pts.keys());
      rest.delete(p.id);
      this.state = rest.size ? { kind: 'drain', ids: rest } : { kind: 'idle' };
      return out;
    }
    if (s.kind === 'drain') {
      s.ids.delete(p.id);
      if (!s.ids.size) this.state = { kind: 'idle' };
    }
    return [];
  }

  cancel(p: PointerSample): GestureAction[] {
    const s = this.state;
    if (s.kind === 'one' && s.id === p.id) return this.reset();
    if (s.kind === 'two' && s.pts.has(p.id)) {
      const rest = new Set(s.pts.keys());
      rest.delete(p.id);
      this.state = rest.size ? { kind: 'drain', ids: rest } : { kind: 'idle' };
      return [];
    }
    if (s.kind === 'drain') return this.up(p);
    return [];
  }

  /**
   * Advance time with no new input. Call this from a timer `holdMs` after a
   * one-finger down so press-and-hold starts the drag while the finger is
   * still motionless.
   */
  poll(t: number): GestureAction[] {
    const s = this.state;
    if (s.kind !== 'one' || s.moved || s.dragging) return [];
    if (t - s.startT < this.opts.holdMs) return [];
    s.dragging = true;
    const out: GestureAction[] = [{ type: 'dragStart' }];
    if (this.mode === 'direct') out.push({ type: 'moveTo', x: s.start.x, y: s.start.y });
    out.push({ type: 'down', button: 'left' });
    return out;
  }

  private click(button: MouseButton, at: Pt): GestureAction[] {
    const out: GestureAction[] = [];
    if (this.mode === 'direct') out.push({ type: 'moveTo', x: at.x, y: at.y });
    out.push({ type: 'down', button }, { type: 'up', button });
    return out;
  }
}
