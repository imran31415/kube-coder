import { describe, expect, it } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';

/*
 * No new raw hex colours outside tokens.css (#1119).
 *
 * A hard-coded `#123456` in a component sheet bypasses the theme, so it looks
 * wrong in light mode and in the Retro skin. UI colours belong in tokens.css
 * as semantic tokens. The few hex values left are listed below with the
 * reason each is NOT a UI colour. Counts are exact, so:
 *   - adding a raw hex anywhere fails (use or add a token instead), and
 *   - removing one fails too, until the allowlist is tightened to match.
 * Comments are ignored, so `#1119`-style issue numbers never count.
 */

const here = dirname(fileURLToPath(import.meta.url));
const srcDir = dirname(here);

const ALLOWLIST: Record<string, { count: number; why: string }> = {
  'routes/security/security.css': {
    count: 20,
    why: 'severity data scale (critical/high/medium/low) per theme and per skin; mirrored in mobile/src/util/scans.ts',
  },
  'routes/board/board.css': {
    count: 12,
    why: 'queue-shape heatmap ramp, validated for lightness steps and surface contrast per theme and skin',
  },
  'routes/hypervisor/walkie.css': {
    count: 10,
    why: 'var(--ok, …) fallbacks for a token only Retro defines, plus #000/#fff used as an alpha mask and as tint/shade mixers, not as colours',
  },
  'routes/hypervisor/hypervisor.css': {
    count: 9,
    why: 'activity-panel series colours (agent/app) per theme and skin, and the three window-dot decorations on the app preview',
  },
  'routes/hypervisor/boardRunCard.css': {
    count: 3,
    why: 'board run status dots (pending/started) and the warn edge, a fixed status palette',
  },
  'routes/hypervisor/brief.css': { count: 1, why: 'var(--ok, …) fallback (the token is only defined by Retro)' },
  'components/SystemAppsMenu.css': { count: 1, why: 'var(--ok, …) fallback (the token is only defined by Retro)' },
  'routes/tasks/detail.css': { count: 1, why: 'the dark letterbox behind the VNC iframe (embedded content, not themed chrome)' },
  'routes/vnc-touch/vncTouch.css': {
    count: 11,
    why: 'the touch VNC viewer (#1113) is always dark: it frames a remote desktop and the mobile app is dark-only, so its palette is fixed in one --vt-* block rather than following the theme',
  },
};

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name);
    if (e.isDirectory()) return cssFiles(full);
    return e.name.endsWith('.css') ? [full] : [];
  });
}

/** Raw hex colours in a sheet, comments stripped. */
function rawHex(src: string): string[] {
  const code = src.replace(/\/\*[\s\S]*?\*\//g, '');
  return [...code.matchAll(/#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b/g)].map((m) => m[0]);
}

describe('raw hex colours (#1119)', () => {
  const counts = new Map<string, number>();
  for (const path of cssFiles(srcDir)) {
    const rel = relative(srcDir, path);
    if (rel === 'styles/tokens.css') continue;
    const n = rawHex(readFileSync(path, 'utf8')).length;
    if (n > 0) counts.set(rel, n);
  }

  it('allows raw hex only in tokens.css and the documented allowlist', () => {
    const unexpected = [...counts].filter(([rel]) => !(rel in ALLOWLIST)).map(([rel, n]) => `${rel}: ${n}`);
    expect(unexpected, `raw hex colours outside tokens.css — use a token:\n  ${unexpected.join('\n  ')}`).toEqual([]);
  });

  it.each(Object.entries(ALLOWLIST))('%s keeps exactly its allowlisted count', (rel, { count }) => {
    expect(counts.get(rel) ?? 0, `${rel}: update the ALLOWLIST count (down, ideally) to match`).toBe(count);
  });

  it('ignores issue numbers in comments', () => {
    expect(rawHex('/* fixes #1119 and #392 */ .a { color: var(--text); }')).toEqual([]);
    expect(rawHex('.a { color: #fff; background: #12171f; }')).toEqual(['#fff', '#12171f']);
  });
});
