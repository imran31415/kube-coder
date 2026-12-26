import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

/*
 * WCAG AA for the Retro skin (#1119, following the #392 rule): every text /
 * surface pair it ships must be ≥4.5:1. Colours are read from tokens.css, so
 * retuning the palette re-runs the check instead of silently regressing.
 */

const here = dirname(fileURLToPath(import.meta.url));
const tokens = readFileSync(join(here, 'tokens.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');

function block(selector: string): Map<string, string> {
  const at = tokens.indexOf(`${selector} {`);
  if (at < 0) throw new Error(`no ${selector} block in tokens.css`);
  const body = tokens.slice(tokens.indexOf('{', at) + 1, tokens.indexOf('}', at));
  const out = new Map<string, string>();
  for (const m of body.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) out.set(m[1], m[2].trim());
  return out;
}

const retro = block(':root[data-skin="retro"]');

/** Resolve a token (or a literal) to a #rrggbb hex through var() chains. */
function hex(nameOrValue: string, seen = new Set<string>()): string {
  let v = nameOrValue.startsWith('--') ? retro.get(nameOrValue) : nameOrValue;
  if (v === undefined) throw new Error(`${nameOrValue} is not set by the retro block`);
  const ref = v.match(/^var\((--[a-z0-9-]+)\)$/);
  if (ref) {
    if (seen.has(ref[1])) throw new Error(`cycle at ${ref[1]}`);
    seen.add(ref[1]);
    return hex(ref[1], seen);
  }
  v = v.toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(v)) v = '#' + [...v.slice(1)].map((c) => c + c).join('');
  if (!/^#[0-9a-f]{6}$/.test(v)) throw new Error(`${nameOrValue} = "${v}" is not an opaque hex colour`);
  return v;
}

function luminance(h: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(h.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(hex(a)), luminance(hex(b))].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

describe('WCAG contrast helper', () => {
  it('matches the reference values', () => {
    expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 5);
    expect(contrast('#ffffff', '#ffffff')).toBeCloseTo(1, 5);
    // #767676 on white is the classic 4.54:1 AA boundary grey.
    expect(contrast('#767676', '#ffffff')).toBeCloseTo(4.54, 2);
  });
});

describe('Retro skin contrast (#1119)', () => {
  // [foreground, background] — the palette pairs named in the issue first,
  // then the semantic tokens as the SPA actually combines them.
  const PAIRS: [string, string][] = [
    ['--ink', '--face'],
    ['--ink-2', '--face'],
    ['--navy', '--face'],
    ['#ffffff', '--navy'],
    ['#ffffff', '--desk'],
    // Secondary text on a navy title bar or band is the face grey.
    ['--face', '--navy'],

    ['--text', '--bg'],
    ['--text', '--surface'],
    ['--text', '--surface-2'],
    ['--text', '--surface-3'],
    ['--text', '--field'],
    ['--text-muted', '--surface'],
    ['--text-muted', '--surface-2'],
    ['--text-muted', '--surface-3'],
    ['--text-subtle', '--surface'],
    ['--text-subtle', '--surface-3'],
    ['--text', '--accent-soft'],
    ['--accent', '--surface'],
    ['--accent', '--surface-2'],
    ['--accent', '--accent-soft'],
    ['--on-accent', '--accent'],
    ['--titlebar-ink', '--titlebar-bg'],
    ['--success', '--surface'],
    ['--warn', '--surface'],
    ['--danger', '--surface'],
    ['--info', '--surface'],
    ['--ok', '--surface'],
    ['--danger', '--bg'],
    ['--warn', '--bg'],

    // Authentic pass: navy title bars, bands and selections carry white
    // text; the light face (hover, pressed taskbar button) and white wells
    // carry ink, muted ink and navy; the warn pill is warn on a white well.
    ['--titlebar-ink', '--navy'],
    ['--ink', '--face-2'],
    ['--ink-2', '--face-2'],
    ['--navy', '--face-2'],
    ['--ink', '--field'],
    ['--ink-2', '--field'],
    ['--navy', '--field'],
    ['--warn', '--field'],
  ];

  it.each(PAIRS)('%s on %s is at least 4.5:1', (fg, bg) => {
    const ratio = contrast(fg, bg);
    expect(ratio, `${fg} (${hex(fg)}) on ${bg} (${hex(bg)}) = ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(4.5);
  });
});

describe('Retro skin non-text contrast (#1119)', () => {
  // WCAG 1.4.11: borders that delimit a control or card need 3:1 against
  // what they sit on, or they vanish on the gray face.
  const EDGES: [string, string][] = [
    ['--border', '--face'],
    ['--border', '--face-2'],
    ['--border', '--field'],
    ['--border-2', '--face'],
    // The dark bevel line and the default button's frame.
    ['--dk', '--face'],
    ['--dk', '--face-2'],
  ];
  it.each(EDGES)('%s against %s is at least 3:1', (edge, bg) => {
    const ratio = contrast(edge, bg);
    expect(ratio, `${edge} on ${bg} = ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(3);
  });
});
