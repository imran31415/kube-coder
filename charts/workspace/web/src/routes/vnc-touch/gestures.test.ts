import { describe, expect, it } from 'vitest';
import { GestureMachine, type GestureAction } from './gestures';

const p = (id: number, x: number, y: number, t: number) => ({ id, x, y, t });
const types = (a: GestureAction[]) => a.map((x) => (x.type === 'down' || x.type === 'up' ? `${x.type}:${x.button}` : x.type));

describe('GestureMachine — trackpad mode', () => {
  it('a quick tap is a left click at the cursor, without moving it', () => {
    const g = new GestureMachine('trackpad');
    expect(g.down(p(1, 100, 100, 0))).toEqual([]);
    const out = g.up(p(1, 102, 101, 120));
    expect(out).toEqual([
      { type: 'down', button: 'left' },
      { type: 'up', button: 'left' },
    ]);
  });

  it('one-finger drag moves the cursor by the finger delta and never clicks', () => {
    const g = new GestureMachine('trackpad');
    g.down(p(1, 100, 100, 0));
    expect(g.move(p(1, 105, 100, 10))).toEqual([]); // inside the slop
    expect(g.move(p(1, 130, 110, 30))).toEqual([{ type: 'move', dx: 25, dy: 10 }]);
    expect(g.move(p(1, 140, 100, 40))).toEqual([{ type: 'move', dx: 10, dy: -10 }]);
    expect(g.up(p(1, 140, 100, 60))).toEqual([]);
  });

  it('two-finger tap is a right click', () => {
    const g = new GestureMachine('trackpad');
    g.down(p(1, 100, 100, 0));
    g.down(p(2, 160, 100, 20));
    const first = g.up(p(1, 100, 100, 140));
    expect(first).toEqual([
      { type: 'down', button: 'right' },
      { type: 'up', button: 'right' },
    ]);
    // The second finger lifting does not click again.
    expect(g.up(p(2, 160, 100, 150))).toEqual([]);
  });

  it('two fingers held too long is not a right click', () => {
    const g = new GestureMachine('trackpad');
    g.down(p(1, 100, 100, 0));
    g.down(p(2, 160, 100, 10));
    expect(g.up(p(1, 100, 100, 900))).toEqual([]);
  });

  it('two-finger drag scrolls in wheel notches with natural direction', () => {
    const g = new GestureMachine('trackpad', { scrollStepPx: 20 });
    g.down(p(1, 100, 300, 0));
    g.down(p(2, 160, 300, 5));
    // Both fingers move up 50px: content follows the fingers → wheel down.
    const out: GestureAction[] = [];
    out.push(...g.move(p(1, 100, 250, 20)));
    out.push(...g.move(p(2, 160, 250, 25)));
    const steps = out.filter((a) => a.type === 'scroll');
    const total = steps.reduce((n, a) => n + (a.type === 'scroll' ? a.dy : 0), 0);
    expect(total).toBe(2); // 50px / 20px per notch, remainder carried
    expect(steps.every((a) => a.type === 'scroll' && a.dx === 0)).toBe(true);
    // A scroll never ends in a right click.
    expect(g.up(p(1, 100, 250, 60))).toEqual([]);
    expect(g.up(p(2, 160, 250, 70))).toEqual([]);
  });

  it('scrolling up and sideways', () => {
    const g = new GestureMachine('trackpad', { scrollStepPx: 10 });
    g.down(p(1, 100, 100, 0));
    g.down(p(2, 120, 100, 0));
    const out = [...g.move(p(1, 70, 140, 10)), ...g.move(p(2, 90, 140, 10))];
    const sum = out.reduce(
      (acc, a) => (a.type === 'scroll' ? { dx: acc.dx + a.dx, dy: acc.dy + a.dy } : acc),
      { dx: 0, dy: 0 },
    );
    // Fingers down 40 → wheel up 4; fingers left 30 → wheel right 3.
    expect(sum).toEqual({ dx: 3, dy: -4 });
  });

  it('press-and-hold then slide is a left-button drag', () => {
    const g = new GestureMachine('trackpad', { holdMs: 300 });
    g.down(p(1, 100, 100, 0));
    expect(g.poll(200)).toEqual([]); // not yet
    expect(types(g.poll(310))).toEqual(['dragStart', 'down:left']);
    expect(g.dragging).toBe(true);
    expect(g.move(p(1, 140, 120, 400))).toEqual([{ type: 'move', dx: 40, dy: 20 }]);
    expect(g.up(p(1, 140, 120, 500))).toEqual([{ type: 'up', button: 'left' }]);
    expect(g.dragging).toBe(false);
  });

  it('the hold still fires if the timer is late and the finger then moves', () => {
    const g = new GestureMachine('trackpad', { holdMs: 300 });
    g.down(p(1, 100, 100, 0));
    // No poll ran; the first move arrives after the hold time.
    expect(types(g.move(p(1, 130, 100, 450)))).toEqual(['dragStart', 'down:left', 'move']);
  });

  it('moving before the hold time cancels the hold', () => {
    const g = new GestureMachine('trackpad', { holdMs: 300 });
    g.down(p(1, 100, 100, 0));
    g.move(p(1, 150, 100, 100));
    expect(g.poll(400)).toEqual([]);
    expect(g.up(p(1, 150, 100, 500))).toEqual([]);
  });

  it('a hold released without sliding is a press-release (long click)', () => {
    const g = new GestureMachine('trackpad', { holdMs: 300 });
    g.down(p(1, 100, 100, 0));
    expect(types(g.up(p(1, 100, 100, 600)))).toEqual(['dragStart', 'down:left', 'up:left']);
  });

  it('three fingers do nothing until all lift', () => {
    const g = new GestureMachine('trackpad');
    g.down(p(1, 0, 0, 0));
    g.down(p(2, 10, 0, 0));
    g.down(p(3, 20, 0, 0));
    expect(g.up(p(1, 0, 0, 50))).toEqual([]);
    expect(g.up(p(2, 0, 0, 50))).toEqual([]);
    expect(g.up(p(3, 0, 0, 50))).toEqual([]);
    // Back to idle: a fresh tap clicks.
    g.down(p(4, 0, 0, 100));
    expect(types(g.up(p(4, 0, 0, 150)))).toEqual(['down:left', 'up:left']);
  });

  it('cancel during a drag releases the button', () => {
    const g = new GestureMachine('trackpad', { holdMs: 300 });
    g.down(p(1, 0, 0, 0));
    g.poll(400);
    expect(g.cancel(p(1, 0, 0, 450))).toEqual([{ type: 'up', button: 'left' }]);
  });
});

describe('GestureMachine — direct mode', () => {
  it('tap clicks under the finger', () => {
    const g = new GestureMachine('direct');
    g.down(p(1, 50, 60, 0));
    expect(g.up(p(1, 51, 60, 100))).toEqual([
      { type: 'moveTo', x: 50, y: 60 },
      { type: 'down', button: 'left' },
      { type: 'up', button: 'left' },
    ]);
  });

  it('hold-and-slide drags from where the finger landed', () => {
    const g = new GestureMachine('direct', { holdMs: 300 });
    g.down(p(1, 50, 60, 0));
    expect(g.poll(320)).toEqual([
      { type: 'dragStart' },
      { type: 'moveTo', x: 50, y: 60 },
      { type: 'down', button: 'left' },
    ]);
    expect(g.move(p(1, 90, 80, 400))).toEqual([{ type: 'moveTo', x: 90, y: 80 }]);
    expect(g.up(p(1, 90, 80, 450))).toEqual([{ type: 'up', button: 'left' }]);
  });

  it('two-finger tap right-clicks between the fingers', () => {
    const g = new GestureMachine('direct');
    g.down(p(1, 100, 100, 0));
    g.down(p(2, 200, 100, 0));
    expect(g.up(p(1, 100, 100, 100))).toEqual([
      { type: 'moveTo', x: 150, y: 100 },
      { type: 'down', button: 'right' },
      { type: 'up', button: 'right' },
    ]);
  });

  it('switching mode mid-drag releases the button', () => {
    const g = new GestureMachine('direct', { holdMs: 100 });
    g.down(p(1, 0, 0, 0));
    g.poll(200);
    expect(g.setMode('trackpad')).toEqual([{ type: 'up', button: 'left' }]);
    expect(g.mode).toBe('trackpad');
  });
});
