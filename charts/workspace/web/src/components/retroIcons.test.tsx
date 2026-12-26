import { render } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { Icon, retroIconSize, type IconName } from './Icon';
import { RETRO_ICON_ROWS, VGA, retroIconRuns } from './retroIcons';
import { RAIL_CHROME_ICONS, ROUTE_ICONS } from './routeIcons';
import { Rail } from './Rail';
import { NAV_GROUPS, NAV_TOP, WORKSPACE_TAIL, navigate } from '../store/router';
import { serverMode } from '../store/server-mode';
import { skin, railCollapsed, previewFullscreen, collapsedRailGroups, autoExpandedGroup } from '../store/ui';

/** The 16-colour VGA palette, the only colours the pixel icons may use. */
const VGA_16 = [
  '#000000', '#ffffff', '#c0c0c0', '#808080', '#000080', '#0000ff', '#008080', '#00ffff',
  '#800000', '#ff0000', '#808000', '#ffff00', '#008000', '#00ff00', '#800080', '#ff00ff',
];

const initialSkin = skin.value;
const initialMode = serverMode.value;
afterEach(() => {
  skin.value = initialSkin;
  serverMode.value = initialMode;
});

describe('retro pixel icons: the artwork', () => {
  it('the palette is exactly the 16 VGA colours', () => {
    expect([...Object.values(VGA)].sort()).toEqual([...VGA_16].sort());
  });

  it.each(Object.entries(RETRO_ICON_ROWS))('%s is a 16x16 grid in the palette, outlined in black', (_name, rows) => {
    expect(rows).toHaveLength(16);
    for (const row of rows!) {
      expect(row).toHaveLength(16);
      expect(row).toMatch(/^[.kwsgnbtcmroyelpf]+$/);
    }
    expect(rows!.join('')).toContain('k');
  });

  it('builds one path per colour, every fill from the palette', () => {
    for (const name of Object.keys(RETRO_ICON_ROWS) as IconName[]) {
      const runs = retroIconRuns(name)!;
      const fills = runs.map((r) => r.fill);
      expect(new Set(fills).size).toBe(fills.length);
      for (const f of fills) expect(VGA_16).toContain(f);
    }
  });

  it('a drawn pixel becomes a 1x1 rectangle at its grid position', () => {
    // files' first outlined row: `.kkkkk..........` at y=2 → one black run x1..5.
    const black = retroIconRuns('files')!.find((r) => r.fill === '#000000')!;
    expect(black.d).toContain('M1 2h5v1h-5z');
  });
});

describe('retro pixel icons: every sidebar entry has one', () => {
  const navPaths = [
    ...NAV_TOP.flatMap((t) => ('path' in t ? [t.path] : [])),
    ...NAV_GROUPS.flatMap((g) => [...(g.landing ? [g.landing] : []), ...g.items.map((i) => i.path)]),
    ...WORKSPACE_TAIL,
  ];

  it('every destination the Rail lists has its own icon (no generic fallback)', () => {
    const missing = navPaths.filter((p) => !(p in ROUTE_ICONS));
    expect(missing).toEqual([]);
  });

  it('every IconName the Rail uses has a retro drawing', () => {
    const used = new Set<IconName>([...navPaths.map((p) => ROUTE_ICONS[p]), ...RAIL_CHROME_ICONS]);
    const undrawn = [...used].filter((n) => !RETRO_ICON_ROWS[n]);
    expect(undrawn).toEqual([]);
  });
});

describe('Icon picks the drawing by skin', () => {
  it('Retro: a crisp 16x16 pixel SVG, hidden from assistive tech, with no stroke', () => {
    skin.value = 'retro';
    const { container } = render(<Icon name="files" />);
    const svg = container.querySelector('svg')!;
    expect(svg.getAttribute('viewBox')).toBe('0 0 16 16');
    expect(svg.getAttribute('shape-rendering')).toBe('crispEdges');
    expect(svg.getAttribute('aria-hidden')).toBe('true');
    expect(svg.getAttribute('stroke')).toBeNull();
    expect(svg.classList.contains('icon-retro')).toBe(true);
    expect(svg.querySelectorAll('path[fill]').length).toBeGreaterThan(1);
  });

  it('Retro: only whole multiples of the grid, never a fractional scale', () => {
    skin.value = 'retro';
    for (const [asked, drawn] of [[12, 16], [14, 16], [16, 16], [18, 16], [20, 16], [24, 32], [32, 32], [48, 32]] as const) {
      expect(retroIconSize(asked)).toBe(drawn);
      const { container, unmount } = render(<Icon name="docs" size={asked} />);
      expect(container.querySelector('svg')!.getAttribute('width')).toBe(String(drawn));
      unmount();
    }
  });

  it('Retro: a name with no drawing keeps its stroke icon', () => {
    skin.value = 'retro';
    const { container } = render(<Icon name="plus" />);
    const svg = container.querySelector('svg')!;
    expect(svg.getAttribute('viewBox')).toBe('0 0 20 20');
    expect(svg.getAttribute('stroke')).toBe('currentColor');
  });

  it('Slate: the stroke icon, never the pixel one', () => {
    skin.value = 'default';
    for (const name of Object.keys(RETRO_ICON_ROWS) as IconName[]) {
      const { container, unmount } = render(<Icon name={name} size={18} />);
      const svg = container.querySelector('svg')!;
      expect(svg.getAttribute('viewBox')).toBe('0 0 20 20');
      expect(svg.getAttribute('width')).toBe('18');
      expect(svg.classList.contains('icon-retro')).toBe(false);
      unmount();
    }
  });

  it('Slate: the names that exist for Retro draw the same stroke icon as before', () => {
    skin.value = 'default';
    const html = (name: IconName) => render(<Icon name={name} />).container.innerHTML;
    expect(html('security')).toBe(html('inbox'));
    expect(html('sidebar-collapse')).toBe(html('chevron-left'));
    expect(html('sidebar-expand')).toBe(html('chevron-right'));
    expect(html('disclosure-open')).toBe(html('chevron-down'));
    expect(html('disclosure-closed')).toBe(html('chevron-right'));
  });
});

describe('Rail icons by skin', () => {
  beforeEach(() => {
    localStorage.clear();
    railCollapsed.value = false;
    previewFullscreen.value = false;
    collapsedRailGroups.value = [];
    autoExpandedGroup.value = null;
    serverMode.value = { ...initialMode, scansEnabled: true, ctoEnabled: true, boardEnabled: true };
    // A route inside Workspace, so the whole tree is open.
    navigate('/desktop', true);
  });

  it('Retro: every icon in the open rail, and the collapse toggle, is a pixel icon', () => {
    skin.value = 'retro';
    const { container } = render(<Rail />);
    const svgs = [...container.querySelectorAll('svg')];
    expect(svgs.length).toBeGreaterThanOrEqual(navPathsCount() + 2);
    expect(svgs.filter((s) => !s.classList.contains('icon-retro')).map((s) => s.outerHTML)).toEqual([]);
    expect(container.querySelector('svg[data-icon="security"]')).not.toBeNull();
    expect(container.querySelector('svg[data-icon="disclosure-open"]')).not.toBeNull();
    expect(container.querySelector('svg[data-icon="sidebar-collapse"]')).not.toBeNull();
  });

  it('Slate: no pixel icon anywhere in the rail', () => {
    skin.value = 'default';
    const { container } = render(<Rail />);
    expect(container.querySelectorAll('svg').length).toBeGreaterThan(0);
    expect(container.querySelector('svg.icon-retro')).toBeNull();
  });
});

function navPathsCount(): number {
  return 1 + NAV_GROUPS.reduce((n, g) => n + (g.landing ? 1 : 0) + g.items.length, 0) + WORKSPACE_TAIL.length;
}
