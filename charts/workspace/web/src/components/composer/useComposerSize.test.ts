import { describe, expect, it } from 'vitest';
import {
  composerLayout,
  AUTO_CAP_RATIO,
  EXPANDED_RATIO,
  MIN_CAP_LINES,
  type ComposerMetrics,
} from './useComposerSize';

// A desktop chat pane like the reported one (~1146x1390 window): 22.5px lines,
// 20px of vertical padding, no border, and a card whose chrome (tool bar +
// attachments row) is 120px.
const LH = 22.5;
const PAD = 20;
function metrics(lines: number, over: Partial<ComposerMetrics> = {}): ComposerMetrics {
  return { pane: 1100, lineHeight: LH, padY: PAD, borderY: 0, scrollHeight: lines * LH + PAD, chrome: 120, ...over };
}

describe('composerLayout — auto-grow', () => {
  it('fits a short draft exactly (no scrollbar, no toggle)', () => {
    const l = composerLayout(metrics(2), false);
    expect(l.height).toBe(Math.ceil(2 * LH + PAD));
    expect(l.lines).toBe(2);
    expect(l.tall).toBe(false);
  });

  it('offers the toggle from three lines', () => {
    expect(composerLayout(metrics(3), false).tall).toBe(true);
  });

  it('grows a 15-line draft well past the old fixed 200px', () => {
    const l = composerLayout(metrics(15), false);
    expect(l.height).toBe(Math.ceil(15 * LH + PAD)); // 358px — all of it visible
    expect(l.height).toBeGreaterThan(200);
  });

  it('caps at a share of the pane, then scrolls', () => {
    const l = composerLayout(metrics(60), false);
    expect(l.cap).toBe(Math.round(1100 * AUTO_CAP_RATIO));
    expect(l.height).toBe(l.cap);
    expect(l.tall).toBe(true);
  });

  it('never caps below six lines, even in a tiny pane (phone + keyboard)', () => {
    const l = composerLayout(metrics(40, { pane: 300 }), false);
    expect(l.cap).toBe(Math.round(MIN_CAP_LINES * LH + PAD));
    expect(l.height).toBe(l.cap);
  });

  it('uses the visual viewport when it is smaller than the pane (iOS keyboard overlay)', () => {
    const l = composerLayout(metrics(60, { pane: 1100, viewport: 700 }), false);
    expect(l.cap).toBe(Math.round(700 * AUTO_CAP_RATIO));
  });

  it('includes the border so a bordered textarea does not scroll by 2px', () => {
    expect(composerLayout(metrics(2, { borderY: 2 }), false).height).toBe(Math.ceil(2 * LH + PAD + 2));
  });

  it('falls back to the six-line cap when the pane is not laid out', () => {
    const l = composerLayout(metrics(40, { pane: 0 }), false);
    expect(l.cap).toBe(Math.round(MIN_CAP_LINES * LH + PAD));
  });
});

describe('composerLayout — expanded', () => {
  it('sizes the card to ~80% of the pane (textarea = 80% − chrome)', () => {
    const l = composerLayout(metrics(2), true);
    expect(l.height).toBe(Math.round(1100 * EXPANDED_RATIO - 120));
  });

  it('never makes the box smaller than the auto-grown height', () => {
    const l = composerLayout(metrics(60, { chrome: 700 }), true);
    expect(l.height).toBe(l.cap);
  });

  it('keeps at least six lines in a cramped pane', () => {
    const l = composerLayout(metrics(1, { pane: 200 }), true);
    expect(l.height).toBe(Math.round(MIN_CAP_LINES * LH + PAD));
  });
});
