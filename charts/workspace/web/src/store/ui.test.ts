import { describe, expect, it, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import {
  theme,
  density,
  skin,
  RETRO_THEME_COLOR,
  WEB_FONT_HREF,
  toasts,
  pushToast,
  dismissToast,
  applyDocumentAttrs,
  collapsedRailGroups,
  autoExpandedGroup,
  isRailGroupExpanded,
  toggleRailGroup,
  expandRailGroup,
  loadCollapsedGroups,
  DEFAULT_COLLAPSED_GROUPS,
} from './ui';

beforeEach(() => {
  toasts.value = [];
  theme.value = 'system';
  density.value = 'comfortable';
  skin.value = 'default';
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.removeAttribute('data-skin');
  document.documentElement.removeAttribute('data-density');
  collapsedRailGroups.value = [];
  autoExpandedGroup.value = null;
  localStorage.clear();
});

describe('theme & density signals', () => {
  it('default to system theme + comfortable density', () => {
    expect(theme.value).toBe('system');
    expect(density.value).toBe('comfortable');
  });

  it('writes to localStorage on change', async () => {
    theme.value = 'dark';
    density.value = 'compact';
    // Effect runs synchronously when signals change.
    const raw = localStorage.getItem('kube-coder.ui');
    expect(raw).toBeTruthy();
    const parsed = JSON.parse(raw!);
    expect(parsed.theme).toBe('dark');
    expect(parsed.density).toBe('compact');
  });
});

describe('applyDocumentAttrs()', () => {
  it('removes data-theme for system, sets it for dark/light', () => {
    applyDocumentAttrs('system', 'comfortable');
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
    expect(document.documentElement.getAttribute('data-density')).toBe('comfortable');

    applyDocumentAttrs('dark', 'compact');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(document.documentElement.getAttribute('data-density')).toBe('compact');

    applyDocumentAttrs('light', 'comfortable');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
  });
});

describe('collapsedRailGroups (#267)', () => {
  it('toggleRailGroup collapses then re-expands a group', () => {
    expect(collapsedRailGroups.value).toEqual([]);
    toggleRailGroup('knowledge');
    expect(collapsedRailGroups.value).toEqual(['knowledge']);
    toggleRailGroup('knowledge');
    expect(collapsedRailGroups.value).toEqual([]);
  });

  it('expandRailGroup reveals transiently without touching the stored prefs', () => {
    toggleRailGroup('workspace');
    expect(collapsedRailGroups.value).toEqual(['workspace']);

    expandRailGroup('workspace');
    // Rendered open...
    expect(isRailGroupExpanded('workspace')).toBe(true);
    // ...but the persisted preference is untouched, so the two-row default
    // survives a visit to a Workspace route.
    expect(collapsedRailGroups.value).toEqual(['workspace']);
    expect(JSON.parse(localStorage.getItem('kc.rail.groups.v2')!)).toEqual([
      'workspace',
    ]);
  });

  it('navigating away re-collapses a transiently revealed group', () => {
    toggleRailGroup('knowledge');
    expandRailGroup('knowledge');
    expect(isRailGroupExpanded('knowledge')).toBe(true);

    expandRailGroup('mission'); // moved to a route in another group
    expect(isRailGroupExpanded('knowledge')).toBe(false);

    expandRailGroup(null); // moved to a route in no group at all
    expect(autoExpandedGroup.value).toBeNull();
  });

  it('an explicit toggle clears the transient reveal', () => {
    toggleRailGroup('workspace');
    expandRailGroup('workspace');
    expect(isRailGroupExpanded('workspace')).toBe(true);

    // Collapsing the group you are standing in must visibly collapse it,
    // not be silently overridden by the auto-reveal.
    toggleRailGroup('workspace'); // -> expands (removes from collapsed)
    toggleRailGroup('workspace'); // -> collapses again
    expect(isRailGroupExpanded('workspace')).toBe(false);
  });

  it('persists under its own versioned key', () => {
    toggleRailGroup('workspace');
    expect(JSON.parse(localStorage.getItem('kc.rail.groups.v2')!)).toEqual(['workspace']);
  });
});

describe('rail group defaults', () => {
  // The signal is initialized once at module load, so exercise the loader
  // directly — it reads localStorage on every call.
  function load(stored: string | null, legacyV1?: string): string[] {
    localStorage.clear();
    if (stored !== null) localStorage.setItem('kc.rail.groups.v2', stored);
    if (legacyV1 !== undefined) localStorage.setItem('kc.rail.groups.v1', legacyV1);
    return loadCollapsedGroups();
  }

  it('collapses Workspace in a browser that never set one', () => {
    expect(DEFAULT_COLLAPSED_GROUPS).toEqual(['workspace']);
    expect(load(null)).toEqual(['workspace']);
  });

  it('keeps a deliberate empty preference expanded', () => {
    // A user who opened Workspace stored `[]`. That is a real preference
    // and must not be overwritten by the default.
    expect(load('[]')).toEqual([]);
  });

  it('keeps an explicit stored preference', () => {
    expect(load('["workspace"]')).toEqual(['workspace']);
  });

  it('ignores ids the rail no longer has', () => {
    // Old three-group ids mean nothing to the Chat + Workspace rail.
    expect(load('["mission","knowledge"]')).toEqual([]);
    expect(load('["knowledge","workspace"]')).toEqual(['workspace']);
  });

  it('migrates off the v1 three-group key: ignores it and removes it', () => {
    // v1 'workspace' meant the old machine group, so neither a v1 `[]` nor a
    // v1 `["workspace"]` says anything about the new Workspace disclosure.
    expect(load(null, '[]')).toEqual(DEFAULT_COLLAPSED_GROUPS);
    expect(localStorage.getItem('kc.rail.groups.v1')).toBeNull();
    expect(load(null, '["workspace","knowledge"]')).toEqual(DEFAULT_COLLAPSED_GROUPS);
    expect(localStorage.getItem('kc.rail.groups.v1')).toBeNull();
    // A v2 preference wins over whatever v1 held.
    expect(load('[]', '["workspace"]')).toEqual([]);
  });

  it('falls back to the default on non-array JSON', () => {
    expect(load('{"workspace":true}')).toEqual(DEFAULT_COLLAPSED_GROUPS);
  });

  it('falls back to the default on corrupt JSON', () => {
    expect(load('not json{')).toEqual(DEFAULT_COLLAPSED_GROUPS);
  });

  it('does not hand out a shared mutable default', () => {
    const a = load(null);
    a.push('mission');
    expect(load(null)).toEqual(DEFAULT_COLLAPSED_GROUPS);
  });
});

describe('toasts', () => {
  it('pushToast adds an entry and dismissToast removes it', () => {
    const id = pushToast('hello', { kind: 'success', ttl: 0 });
    expect(toasts.value).toHaveLength(1);
    expect(toasts.value[0].message).toBe('hello');
    expect(toasts.value[0].kind).toBe('success');
    dismissToast(id);
    expect(toasts.value).toHaveLength(0);
  });

  it('auto-dismisses after ttl', async () => {
    pushToast('temp', { ttl: 30 });
    expect(toasts.value).toHaveLength(1);
    await new Promise((r) => setTimeout(r, 60));
    expect(toasts.value).toHaveLength(0);
  });
});

describe('skin (#1119)', () => {
  async function freshUi(stored: unknown) {
    localStorage.setItem('kube-coder.ui', typeof stored === 'string' ? stored : JSON.stringify(stored));
    vi.resetModules();
    return await import('./ui');
  }

  it('starts on Retro in a browser with nothing saved', async () => {
    localStorage.clear();
    vi.resetModules();
    expect((await import('./ui')).skin.value).toBe('retro');
  });

  it('keeps a saved Slate choice', async () => {
    expect((await freshUi({ theme: 'dark', skin: 'default' })).skin.value).toBe('default');
  });

  it('persists the skin in the kube-coder.ui blob next to theme', () => {
    skin.value = 'retro';
    const parsed = JSON.parse(localStorage.getItem('kube-coder.ui')!);
    expect(parsed.skin).toBe('retro');
    expect(parsed.theme).toBe('system');
  });

  it('restores a stored retro skin on load', async () => {
    const ui = await freshUi({ theme: 'dark', skin: 'retro' });
    expect(ui.skin.value).toBe('retro');
    // Theme is its own axis: it survives untouched underneath the skin.
    expect(ui.theme.value).toBe('dark');
  });

  it('falls back to Retro for a missing, unknown or malformed value', async () => {
    for (const bad of ['neon', 42, null, ['retro'], { name: 'retro' }]) {
      const ui = await freshUi({ theme: 'light', skin: bad });
      expect(ui.skin.value, `skin ${JSON.stringify(bad)}`).toBe('retro');
    }
    expect((await freshUi({ theme: 'light' })).skin.value).toBe('retro');
    expect((await freshUi('{not json')).skin.value).toBe('retro');
  });

  it('applies data-skin="retro" to <html> and removes it again', () => {
    applyDocumentAttrs('system', 'comfortable', 'retro');
    expect(document.documentElement.getAttribute('data-skin')).toBe('retro');
    applyDocumentAttrs('system', 'comfortable', 'default');
    expect(document.documentElement.hasAttribute('data-skin')).toBe(false);
  });

  it('keeps theme and density independent of the skin', () => {
    applyDocumentAttrs('dark', 'compact', 'retro');
    const html = document.documentElement;
    expect(html.getAttribute('data-skin')).toBe('retro');
    expect(html.getAttribute('data-theme')).toBe('dark');
    expect(html.getAttribute('data-density')).toBe('compact');
  });

  it('follows the skin signal reactively', () => {
    skin.value = 'retro';
    expect(document.documentElement.getAttribute('data-skin')).toBe('retro');
    skin.value = 'default';
    expect(document.documentElement.hasAttribute('data-skin')).toBe(false);
  });

  it('points <meta name="theme-color"> at the retro desk and restores Slate', () => {
    document.head.innerHTML =
      '<meta name="theme-color" content="#12171f" media="(prefers-color-scheme: dark)">' +
      '<meta name="theme-color" content="#f6f7f9" media="(prefers-color-scheme: light)">' +
      '<link id="kc-web-font">'; // stand-in, see src/test/setup.ts
    const metas = () => [...document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')].map((m) => m.content);
    applyDocumentAttrs('system', 'comfortable', 'retro');
    expect(metas()).toEqual([RETRO_THEME_COLOR, RETRO_THEME_COLOR]);
    applyDocumentAttrs('system', 'comfortable', 'default');
    expect(metas()).toEqual(['#12171f', '#f6f7f9']);
  });

  it('never requests the web font while Retro is on, and loads it for the default skin', () => {
    document.head.innerHTML = '';
    // Record what ui.ts appends, then defuse rel=stylesheet: happy-dom cannot
    // load external CSS and would log an error for the real link.
    const appended: { rel: string; href: string }[] = [];
    const append = document.head.appendChild.bind(document.head);
    const spy = vi.spyOn(document.head, 'appendChild').mockImplementation(<T extends Node>(node: T): T => {
      const link = node as unknown as HTMLLinkElement;
      appended.push({ rel: link.rel, href: link.getAttribute('href') ?? '' });
      link.rel = 'x-test';
      return append(node);
    });
    applyDocumentAttrs('system', 'comfortable', 'retro');
    expect(document.getElementById('kc-web-font')).toBeNull();
    applyDocumentAttrs('system', 'comfortable', 'default');
    expect(appended).toEqual([{ rel: 'stylesheet', href: WEB_FONT_HREF }]);
    const link = document.getElementById('kc-web-font') as HTMLLinkElement | null;
    expect(link?.getAttribute('href')).toBe(WEB_FONT_HREF);
    // Switching back to Retro does not add a second copy.
    applyDocumentAttrs('system', 'comfortable', 'retro');
    applyDocumentAttrs('system', 'comfortable', 'default');
    expect(document.querySelectorAll('#kc-web-font')).toHaveLength(1);
    spy.mockRestore();
  });

  it('index.html boots the same font URL, and only outside Retro', () => {
    const html = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'index.html'), 'utf8');
    expect(html).toContain(WEB_FONT_HREF);
    // No static stylesheet <link> to the font: it would load under Retro too.
    expect(html).not.toMatch(/<link[^>]+fonts\.googleapis\.com/);
    expect(html).toMatch(/skin === 'retro'/);
  });

  it('index.html boots the same skin ui.ts loads', async () => {
    const page = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'index.html'), 'utf8');
    const boot = page.match(/<script>([\s\S]*?)<\/script>/)![1];
    for (const stored of ['{}', '{"skin":"retro"}', '{"skin":"default"}', '{"skin":"neon"}', 'null', '{not json']) {
      const ui = await freshUi(stored);
      const loaded = ui.skin.value;
      // Importing ui.ts rewrote the blob and set the attribute; start over.
      localStorage.setItem('kube-coder.ui', stored);
      document.documentElement.removeAttribute('data-skin');
      const append = vi.spyOn(document.head, 'appendChild').mockImplementation((n) => n);
      new Function(boot)();
      append.mockRestore();
      expect(document.documentElement.getAttribute('data-skin') ?? 'default', stored).toBe(loaded);
    }
  });
});
