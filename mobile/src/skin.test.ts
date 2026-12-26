import { describe, expect, it, vi } from 'vitest';

vi.mock('react-native', () => ({
  Platform: { select: (o: Record<string, unknown>) => o.default },
}));

import { retroChrome, retroColors, retroPalette as p } from './retro';
import { SKIN_KEY, loadSkin, parseSkin, saveSkin } from './skin';
import { SEVERITY_COLORS_RETRO } from './util/scans';

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

describe('the saved skin', () => {
  it('falls back to the default for anything unknown', () => {
    expect(parseSkin('retro')).toBe('retro');
    expect(parseSkin('default')).toBe('default'); // a saved Slate choice survives
    for (const raw of [null, undefined, '', 'Retro', 'dark']) expect(parseSkin(raw)).toBe('retro');
  });

  it('uses a key the desktop core accepts', () => {
    expect(SKIN_KEY).toMatch(/^kc\.[A-Za-z0-9._:-]+$/);
    expect(SKIN_KEY.startsWith('kc.session.')).toBe(false); // those are never written to disk
  });

  it('starts on the default when storage throws or never answers', async () => {
    expect(await loadSkin(() => Promise.reject(new Error('no')))).toBe('retro');
    expect(await loadSkin(() => new Promise(() => {}), 5)).toBe('retro');
    expect(await loadSkin(async () => 'default')).toBe('default');
  });

  it('reports a write that did not stick', async () => {
    const kv = new Map<string, string>();
    const store = {
      getItem: async (k: string) => kv.get(k) ?? null,
      setItem: async (k: string, v: string) => void kv.set(k, v),
    };
    expect(await saveSkin('retro', store)).toBe(true);
    expect(await saveSkin('default', store)).toBe(true);
    // storage.ts swallows write errors, so a lost write looks like this.
    expect(await saveSkin('retro', { ...store, setItem: async () => {} })).toBe(false);
  });
});

describe('applySkin', () => {
  it('leaves the Slate skin alone, and retro overwrites it in place', async () => {
    vi.resetModules();
    const theme = await import('./theme');
    const before = JSON.stringify([theme.colors, theme.gradients, theme.radius]);
    const { colors, chrome } = theme;
    theme.applySkin('default');
    expect(JSON.stringify([theme.colors, theme.gradients, theme.radius])).toBe(before);
    expect(Object.values(chrome).every((s) => Object.keys(s).length === 0)).toBe(true);
    expect(theme.round(17)).toBe(17);

    theme.applySkin('retro');
    expect(theme.currentSkin()).toBe('retro');
    expect(colors).toEqual(retroColors); // same object call sites already hold
    expect(chrome).toEqual(retroChrome);
    expect(theme.radius.pill).toBe(0);
    expect(theme.round(17)).toBe(0);
    expect(theme.shadow.glow('#fff')).toEqual({});
  });
});

describe('retro contrast (WCAG AA)', () => {
  const surfaces = { bg: retroColors.bg, card: retroColors.card, field2: p.field2, field: p.field };
  const text = ['text', 'textMuted', 'textFaint', 'accent', 'success', 'warning', 'danger', 'info'] as const;
  for (const [name, surface] of Object.entries(surfaces)) {
    it(`text on ${name} is at least 4.5:1`, () => {
      for (const t of text) expect(contrast(retroColors[t], surface), t).toBeGreaterThanOrEqual(4.5);
      for (const [k, c] of Object.entries(SEVERITY_COLORS_RETRO))
        expect(contrast(c, surface), k).toBeGreaterThanOrEqual(4.5);
    });
  }
  it('text on fills and title bars is at least 4.5:1', () => {
    expect(contrast(retroColors.accentText, retroColors.accent)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(retroColors.accentText, p.teal)).toBeGreaterThanOrEqual(4.5);
    expect(contrast('#ffffff', p.navy)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(p.navyInk, p.navy)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(retroColors.termText, retroColors.termBg)).toBeGreaterThanOrEqual(4.5);
  });
  it('frames are at least 3:1 on both faces', () => {
    for (const s of [p.face, p.face2]) expect(contrast(p.edge, s)).toBeGreaterThanOrEqual(3);
  });
});
