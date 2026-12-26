import { describe, expect, it } from 'vitest';
import type { VncSession } from './backend';
import { TouchInputController, type FrameRect } from './controller';
import { XK } from './keysyms';
import { ModifierLatch } from './modifiers';

type Ev =
  | { kind: 'ptr'; x: number; y: number; mask: number }
  | { kind: 'key'; keysym: number; down: boolean };

function fakeSession() {
  const log: Ev[] = [];
  const pasted: string[] = [];
  const s: VncSession = {
    pointer: (x, y, mask) => log.push({ kind: 'ptr', x, y, mask }),
    key: (keysym, _code, down) => log.push({ kind: 'key', keysym, down }),
    pasteClipboard: (t) => pasted.push(t),
    frame: () => null,
    disconnect: () => {},
  };
  return { s, log, pasted };
}

const RECT: FrameRect = { left: 10, top: 20, width: 400, height: 200 };

function setup(mode: 'trackpad' | 'direct' = 'trackpad') {
  const c = new TouchInputController(() => RECT, mode, { trackpadGain: 1 });
  const f = fakeSession();
  c.attach(f.s);
  return { c, ...f };
}

const keys = (log: Ev[]) =>
  log.filter((e): e is Extract<Ev, { kind: 'key' }> => e.kind === 'key').map((e) => `${e.down ? '+' : '-'}${e.keysym.toString(16)}`);
const masks = (log: Ev[]) => log.filter((e) => e.kind === 'ptr').map((e) => (e as { mask: number }).mask);

describe('ModifierLatch', () => {
  it('cycles off → once → locked → off', () => {
    const m = new ModifierLatch();
    expect(m.tap('ctrl')).toBe('once');
    expect(m.tap('ctrl')).toBe('locked');
    expect(m.tap('ctrl')).toBe('off');
  });

  it('one-shot is spent by one consume; locked survives it', () => {
    const m = new ModifierLatch();
    m.tap('ctrl'); // once
    m.tap('alt');
    m.tap('alt'); // locked
    expect(m.consume()).toEqual(['ctrl', 'alt']);
    expect(m.consume()).toEqual(['alt']);
    expect(m.get('ctrl')).toBe('off');
    expect(m.get('alt')).toBe('locked');
  });
});

describe('TouchInputController — keys and modifiers', () => {
  it('a one-shot Ctrl wraps exactly the next key, pressed and released in order', () => {
    const { c, log } = setup();
    c.tapModifier('ctrl');
    c.tapModifier('shift');
    c.typeText('t');
    expect(keys(log)).toEqual(['+ffe3', '+ffe1', '+74', '-74', '-ffe1', '-ffe3']);
    log.length = 0;
    c.typeText('t');
    expect(keys(log)).toEqual(['+74', '-74']); // spent
  });

  it('a locked modifier applies to every key until tapped off', () => {
    const { c, log } = setup();
    c.tapModifier('alt');
    c.tapModifier('alt'); // locked
    c.tapNamed('Tab');
    c.tapNamed('Tab');
    expect(keys(log)).toEqual(['+ffe9', '+ff09', '-ff09', '-ffe9', '+ffe9', '+ff09', '-ff09', '-ffe9']);
    c.tapModifier('alt'); // off
    log.length = 0;
    c.tapNamed('Escape');
    expect(keys(log)).toEqual([`+${XK.Escape.toString(16)}`, `-${XK.Escape.toString(16)}`]);
  });

  it('a one-shot modifier also applies to the next click (Ctrl+click), held through the click', () => {
    const { c, log } = setup();
    c.tapModifier('ctrl');
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 });
    c.pointerUp({ id: 1, x: 100, y: 100, t: 100 });
    // Ctrl down, button down, button up, Ctrl up.
    const seq = log.map((e) => (e.kind === 'key' ? `${e.down ? '+' : '-'}key` : `ptr${e.mask}`));
    expect(seq).toEqual(['+key', 'ptr1', 'ptr0', '-key']);
    expect(c.modifiers.get('ctrl')).toBe('off');
  });

  it('physical-keyboard modifiers merge with the latch without doubling', () => {
    const { c, log } = setup();
    c.tapModifier('ctrl');
    c.typeText('c', ['ctrl']);
    expect(keys(log)).toEqual(['+ffe3', '+63', '-63', '-ffe3']);
  });

  it('types non-Latin text as Unicode keysyms and newlines as Return', () => {
    const { c, log } = setup();
    c.typeText('é€\n');
    expect(keys(log)).toEqual(['+e9', '-e9', '+10020ac', '-10020ac', '+ff0d', '-ff0d']);
  });
});

describe('TouchInputController — pointer', () => {
  it('starts the trackpad cursor at the centre and moves it by the finger delta', () => {
    const { c, log } = setup();
    expect(c.cursorClient()).toEqual({ x: 210, y: 120 });
    c.pointerDown({ id: 1, x: 300, y: 300, t: 0 });
    c.pointerMove({ id: 1, x: 340, y: 310, t: 20 });
    expect(c.cursorClient()).toEqual({ x: 250, y: 130 });
    const last = log[log.length - 1] as { x: number; y: number; mask: number };
    expect(last.x).toBeCloseTo(240);
    expect(last.y).toBeCloseTo(110);
    expect(last.mask).toBe(0);
  });

  it('clamps the cursor to the remote screen', () => {
    const { c, log } = setup();
    c.pointerDown({ id: 1, x: 0, y: 0, t: 0 });
    c.pointerMove({ id: 1, x: 5000, y: 5000, t: 20 });
    const last = log[log.length - 1] as { x: number; y: number };
    expect(last.x).toBe(399);
    expect(last.y).toBe(199);
  });

  it('direct-mode tap clicks at the finger, in frame coordinates', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 110, y: 70, t: 0 });
    c.pointerUp({ id: 1, x: 110, y: 70, t: 50 });
    expect(log).toEqual([
      { kind: 'ptr', x: 100, y: 50, mask: 0 },
      { kind: 'ptr', x: 100, y: 50, mask: 1 },
      { kind: 'ptr', x: 100, y: 50, mask: 0 },
    ]);
  });

  it('two-finger tap sends the right button', () => {
    const { c, log } = setup();
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 });
    c.pointerDown({ id: 2, x: 140, y: 100, t: 10 });
    c.pointerUp({ id: 1, x: 100, y: 100, t: 100 });
    c.pointerUp({ id: 2, x: 140, y: 100, t: 110 });
    expect(masks(log)).toEqual([4, 0]);
  });

  it('scroll notches press and release wheel buttons 4/5', () => {
    const { c, log } = setup();
    c.scroll(0, 2);
    c.scroll(0, -1);
    expect(masks(log)).toEqual([16, 0, 16, 0, 8, 0]);
  });

  it('hold-and-slide holds button 1 for the whole drag', () => {
    const { c, log } = setup();
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 });
    c.poll(350);
    c.pointerMove({ id: 1, x: 150, y: 100, t: 400 });
    c.pointerMove({ id: 1, x: 200, y: 100, t: 450 });
    c.pointerUp({ id: 1, x: 200, y: 100, t: 500 });
    expect(masks(log)).toEqual([1, 1, 1, 0]);
  });

  it('sends nothing with no session attached', () => {
    const c = new TouchInputController(() => RECT);
    expect(() => c.typeText('x')).not.toThrow();
  });
});

describe('TouchInputController — review fixes (#1133)', () => {
  it('rebuilds the mouse button mask from PointerEvent.buttons, so a release it never saw cannot leave a button held', () => {
    const { c, log } = setup();
    c.mouse(110, 70, 1); // left pressed on the screen
    c.mouse(120, 70, 0); // …released elsewhere: the next move reports no buttons
    c.mouse(130, 70, 0);
    expect(masks(log)).toEqual([1, 0, 0]);
  });

  it('maps chorded DOM buttons (1=left, 2=right, 4=middle) to RFB bits (1=left, 2=middle, 4=right)', () => {
    const { c, log } = setup();
    c.mouse(110, 70, 1);
    c.mouse(110, 70, 1 | 2); // right added while left is held
    c.mouse(110, 70, 2);
    c.mouse(110, 70, 4); // middle only
    c.mouse(110, 70, 0);
    expect(masks(log)).toEqual([1, 5, 4, 2, 0]);
  });

  it('reset() zeroes a held button and releases modifiers held for the click', () => {
    const { c, log } = setup();
    c.tapModifier('ctrl');
    c.mouse(110, 70, 1);
    c.reset();
    expect(keys(log)).toEqual(['+ffe3', '-ffe3']);
    expect(masks(log)).toEqual([1, 0]);
    log.length = 0;
    // Later hovering carries no button.
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 });
    c.pointerMove({ id: 1, x: 160, y: 100, t: 20 });
    expect(masks(log).every((m) => m === 0)).toBe(true);
  });

  it('presses physical-keyboard modifiers around a mouse click (Shift-click, Ctrl-click)', () => {
    const { c, log } = setup();
    c.mouse(110, 70, 1, ['shift']);
    c.mouse(110, 70, 0, ['shift']);
    const seq = log.map((e) => (e.kind === 'key' ? `${e.down ? '+' : '-'}${e.keysym.toString(16)}` : `ptr${e.mask}`));
    expect(seq).toEqual(['+ffe1', 'ptr1', 'ptr0', '-ffe1']);
  });

  it('merges physical modifiers with the latch for a click without pressing one twice', () => {
    const { c, log } = setup();
    c.tapModifier('ctrl');
    c.mouse(110, 70, 1, ['ctrl', 'alt']);
    c.mouse(110, 70, 0);
    expect(keys(log)).toEqual(['+ffe3', '+ffe9', '-ffe9', '-ffe3']);
  });

  it('applies physical modifiers held during a touch tap (iPad with a keyboard)', () => {
    const { c, log } = setup();
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 }, ['ctrl']);
    c.pointerUp({ id: 1, x: 100, y: 100, t: 80 }, ['ctrl']);
    const seq = log.map((e) => (e.kind === 'key' ? `${e.down ? '+' : '-'}key` : `ptr${e.mask}`));
    expect(seq).toEqual(['+key', 'ptr1', 'ptr0', '-key']);
  });
});

describe('TouchInputController — review fixes, round 2 (#1133)', () => {
  // RECT spans x 10..410, y 20..220; (200, 400) is in the letterbox below it.
  it('Direct mode ignores a tap on the letterbox instead of clicking the nearest screen edge', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 200, y: 400, t: 0 });
    c.pointerUp({ id: 1, x: 200, y: 400, t: 60 });
    expect(log).toEqual([]);
    // A tap on the screen itself still clicks there.
    c.pointerDown({ id: 2, x: 210, y: 120, t: 200 });
    c.pointerUp({ id: 2, x: 210, y: 120, t: 260 });
    expect(masks(log)).toEqual([0, 1, 0]);
  });

  it('Direct mode ignores a press-and-hold on the letterbox too', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 200, y: 400, t: 0 });
    c.poll(400);
    c.pointerMove({ id: 1, x: 200, y: 150, t: 450 });
    c.pointerUp({ id: 1, x: 200, y: 150, t: 500 });
    expect(log).toEqual([]);
  });

  it('a Direct-mode drag that starts on the screen may still slide off it (clamped to the edge)', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 200, y: 200, t: 0 });
    c.poll(400); // hold: button down
    c.pointerMove({ id: 1, x: 200, y: 400, t: 450 });
    c.pointerUp({ id: 1, x: 200, y: 400, t: 500 });
    const ptrs = log.filter((e) => e.kind === 'ptr') as { y: number; mask: number }[];
    expect(ptrs.map((p) => p.mask)).toEqual([0, 1, 1, 0]);
    expect(ptrs[2].y).toBe(199); // bottom row, not past it
  });

  it('Trackpad mode still clicks at the cursor when the tap lands on the letterbox', () => {
    const { c, log } = setup('trackpad');
    c.pointerDown({ id: 1, x: 200, y: 400, t: 0 });
    c.pointerUp({ id: 1, x: 200, y: 400, t: 60 });
    expect(masks(log)).toEqual([1, 0]);
  });

  it('mouse: a press on the letterbox is ignored until released; hover there sends nothing', () => {
    const { c, log } = setup();
    c.mouse(200, 400, 0); // hover below the screen
    c.mouse(200, 400, 1); // press there
    c.mouse(200, 150, 1); // drag onto the screen with it still held
    c.mouse(200, 150, 0); // release
    expect(masks(log)).toEqual([0, 0]); // only the on-screen moves, no button
    // A press on the screen dragged off it keeps the button, clamped, until release.
    log.length = 0;
    c.mouse(200, 150, 1);
    c.mouse(200, 400, 1);
    c.mouse(200, 400, 0);
    expect(masks(log)).toEqual([1, 1, 0]);
  });

  it('a pointercancel from a finger outside the gesture does not drop a hold-and-slide drag', () => {
    const { c, log } = setup();
    c.pointerDown({ id: 1, x: 100, y: 100, t: 0 });
    c.poll(400); // left button held
    c.pointerDown({ id: 2, x: 300, y: 100, t: 420 }); // ignored during a drag
    c.pointerCancel({ id: 2, x: 300, y: 100, t: 430 });
    expect(masks(log)).toEqual([1]);
    expect(c.gestures.dragging).toBe(true);
    c.pointerMove({ id: 1, x: 150, y: 100, t: 450 });
    expect(masks(log).at(-1)).toBe(1);
    // Cancelling the finger that owns the drag does release it.
    c.pointerCancel({ id: 1, x: 150, y: 100, t: 460 });
    expect(masks(log).at(-1)).toBe(0);
  });

  it('typeText presses Return once per line break, whatever the line endings (CRLF, CR, LF)', () => {
    const { c, log } = setup();
    c.typeText('a\r\nb\rc\nd');
    const returns = keys(log).filter((k) => k === `+${XK.Return.toString(16)}`);
    expect(returns).toHaveLength(3);
    expect(keys(log).filter((k) => k.startsWith('+'))).toEqual(['+61', '+ff0d', '+62', '+ff0d', '+63', '+ff0d', '+64']);
  });
});

describe('TouchInputController — final review (#1135): two-finger gestures across the letterbox', () => {
  // RECT spans x 10..410, y 20..220; y = 400 is the letterbox below it.
  const ptrs = (log: Ev[]) => log.filter((e) => e.kind === 'ptr') as { x: number; y: number; mask: number }[];

  it('Direct: one finger on the screen + one on the letterbox is a two-finger tap (right click), not a left click', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 210, y: 120, t: 0 });
    c.pointerDown({ id: 2, x: 210, y: 400, t: 30 });
    c.pointerUp({ id: 2, x: 210, y: 400, t: 90 });
    c.pointerUp({ id: 1, x: 210, y: 120, t: 100 });
    expect(masks(log)).not.toContain(BUTTON_LEFT);
    expect(masks(log).slice(-2)).toEqual([4, 0]);
    // The centroid (210, 260) is off the screen: click at the finger on it, not the clamped edge.
    expect(ptrs(log).at(-1)).toMatchObject({ x: 200, y: 100 });
  });

  it('Direct: the same holds when the letterbox finger lands first, within a two-finger tap', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 2, x: 210, y: 400, t: 0 });
    c.pointerDown({ id: 1, x: 210, y: 120, t: 40 });
    c.pointerUp({ id: 1, x: 210, y: 120, t: 100 });
    c.pointerUp({ id: 2, x: 210, y: 400, t: 110 });
    expect(masks(log)).not.toContain(BUTTON_LEFT);
    expect(masks(log).slice(-2)).toEqual([4, 0]);
  });

  it('Direct: a thumb resting on the letterbox does not turn a later tap into a right click', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 2, x: 210, y: 400, t: 0 });
    c.pointerDown({ id: 1, x: 210, y: 120, t: 1000 });
    c.pointerUp({ id: 1, x: 210, y: 120, t: 1060 });
    expect(masks(log).slice(-2)).toEqual([1, 0]);
    expect(masks(log)).not.toContain(4);
  });

  it('Direct: resting then dragging with one finger on each scrolls; it never starts a press-and-hold drag', () => {
    const { c, log } = setup('direct');
    c.pointerDown({ id: 1, x: 210, y: 150, t: 0 });
    c.pointerDown({ id: 2, x: 210, y: 400, t: 30 });
    c.poll(400); // still resting past the hold threshold
    for (let i = 1; i <= 4; i++) {
      c.pointerMove({ id: 1, x: 210, y: 150 - i * 15, t: 400 + i * 20 });
      c.pointerMove({ id: 2, x: 210, y: 400 - i * 15, t: 400 + i * 20 });
    }
    c.pointerUp({ id: 1, x: 210, y: 90, t: 520 });
    c.pointerUp({ id: 2, x: 210, y: 340, t: 530 });
    expect(c.gestures.dragging).toBe(false);
    expect(masks(log)).not.toContain(BUTTON_LEFT);
    expect(masks(log).filter((m) => m === 16).length).toBeGreaterThan(0); // wheel down
  });
});

const BUTTON_LEFT = 1;
