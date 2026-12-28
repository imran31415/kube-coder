import type { IconName } from './Icon';

/*
 * Pixel-art icons for the Retro skin (#1119).
 *
 * Original drawings in the style of mid-90s desktop icons: a 16x16 grid, a
 * 1px black outline, light from the top-left (white highlight edges, grey
 * shadow edges) and the 16-colour VGA palette. None of them is copied or
 * traced from an operating system or from an icon pack taken from one.
 *
 * Each icon is 16 rows of 16 characters. A character is one pixel: `.` is
 * transparent and every other character is a key in VGA below. Edit a row
 * and the SVG follows; retroIcons.test.ts checks the grid and the palette.
 *
 * Raw hex is fine here: the 16 values below are the fixed palette the
 * artwork is drawn in, not UI colours, so they are not theme tokens. The
 * raw-hex lint (rawColors.test.ts) only covers stylesheets.
 */
export const VGA = {
  k: '#000000', // black
  w: '#ffffff', // white
  s: '#c0c0c0', // silver
  g: '#808080', // grey
  n: '#000080', // navy
  b: '#0000ff', // blue
  t: '#008080', // teal
  c: '#00ffff', // cyan
  m: '#800000', // maroon
  r: '#ff0000', // red
  o: '#808000', // olive
  y: '#ffff00', // yellow
  e: '#008000', // green
  l: '#00ff00', // lime
  p: '#800080', // purple
  f: '#ff00ff', // fuchsia
} as const;

export type VgaKey = keyof typeof VGA;

export const RETRO_ICON_ROWS: Partial<Record<IconName, readonly string[]>> = {
  // Chat: two speech balloons, a yellow one behind a white one.
  hypervisor: [
    '................',
    '................',
    '.....kkkkkkkkk..',
    '....kwyyyyyyyyk.',
    '....kyyyyyyyyok.',
    '.kkkkkkkkkyyyok.',
    'kwwwwwwwwwkyyok.',
    'kwnnnnnnwwkyyok.',
    'kwwwwwwwwwkook..',
    'kwnnnnnwwwkkk...',
    'kwwwwwwwwwk.....',
    'kssssssssgk.....',
    '.kkksskkkk......',
    '...ksk..........',
    '...kk...........',
    '................',
  ],
  // Workspace: two cascaded windows, the inactive one grey behind the active one.
  workspace: [
    '....kkkkkkkkkkkk',
    '....kwwwwwwwwwgk',
    '....kwgggggggggk',
    '....kwgggggggggk',
    'kkkkkkkkkkkkssgk',
    'kwwwwwwwwwgkwwgk',
    'kwnnnnnnnngkwwgk',
    'kwnwwwnnnngkwwgk',
    'kwssssssssgkwwgk',
    'kwwwwwwwwwgkgggk',
    'kwcttwwyywgkkkkk',
    'kwtttwyyywgk....',
    'kwtttwyyywgk....',
    'kwwwwwwwwwgk....',
    'kggggggggggk....',
    'kkkkkkkkkkkk....',
  ],
  // Overview (Mission Control): a bar chart.
  mission: [
    '................',
    '.k..............',
    '.k.........kkkk.',
    '.k.........kctk.',
    '.k.........kctk.',
    '.k...kkkk..kctk.',
    '.k...kyok..kctk.',
    '.k...kyokkkkctk.',
    '.k...kyoklekctk.',
    '.kkkkkyoklekctk.',
    '.kkrmkyoklekctk.',
    '.kkrmkyoklekctk.',
    '.kkrmkyoklekctk.',
    '.kkrmkyoklekctk.',
    '.kkkkkkkkkkkkkkk',
    '................',
  ],
  // Factory: a sawtooth-roofed works with a smoking chimney and lit windows.
  board: [
    '................',
    '....gwg.........',
    '...gwwg.........',
    '..gwg...........',
    '.kkk.....k.....k',
    '.kmk....kk....kk',
    '.krk...kwk...kwk',
    '.kmk..kwsk..kwsk',
    '.kmk.kwssk.kwssk',
    '.kmkkwssskkwsssk',
    'kwssssssssssssgk',
    'kwkkskkskkskksgk',
    'kwyysyysyysyysgk',
    'kwsssskkksssssgk',
    'kwsssskmksssssgk',
    'kkkkkkkkkkkkkkkk',
  ],
  // Feed: a newspaper with a headline, a photo and columns.
  feed: [
    '................',
    '................',
    '.kkkkkkkkkkkkk..',
    '.kwwwwwwwwwwwkk.',
    '.kwkkkkkkkkkwksk',
    '.kwkkkkkkkkkwksk',
    '.kwwwwwwwwwwwksk',
    '.kwbbbbwgggwwksk',
    '.kwbcbbwwwwwwksk',
    '.kwbbbbwgggwwksk',
    '.kwwwwwwwwwwwksk',
    '.kwgggwgggggwksk',
    '.kwwwwwwwwwwwksk',
    '.kwgggwggggwwksk',
    '.kkkkkkkkkkkkksk',
    '..kkkkkkkkkkkkk.',
  ],
  // Builds: a claw hammer.
  tasks: [
    '................',
    '.....kkkkkkkk...',
    '...kkwwwwwwwwk..',
    '.kkwssssssssssk.',
    'kwsskkksssssssk.',
    'kk...kwgggggggk.',
    '.....kkkyokkkkk.',
    '.......kyok.....',
    '.......kyok.....',
    '.......kyok.....',
    '.......kyok.....',
    '.......krmk.....',
    '.......krmk.....',
    '.......krmk.....',
    '.......kmmk.....',
    '.......kkkk.....',
  ],
  // Pull requests: a branch, and a second one whose arrow points back into it.
  pulls: [
    'kkkkk...........',
    'kwcck...k.......',
    'kcbbk..kwkkkkk..',
    'kcbnk.kwwwwwwk..',
    'kkkkk..kwkkkwk..',
    '.kwk....k..kwk..',
    '.kwk.......kwk..',
    '.kwk.......kwk..',
    '.kwk.......kwk..',
    '.kwk.......kwk..',
    '.kwk.......kwk..',
    'kkkkk.....kkkkk.',
    'kwcck.....kwllk.',
    'kcbbk.....kleek.',
    'kcbnk.....kleek.',
    'kkkkk.....kkkkk.',
  ],
  // Usage: a gauge, its needle well into the yellow.
  usage: [
    '................',
    '................',
    '.....kkkkkk.....',
    '...kkwwwwwwkk...',
    '..kwwelwwyrrwk..',
    '.kwwelwwwyyrrgk.',
    '.kwelwwwwwkyrgk.',
    'kwwlwwwwwkwwwwgk',
    'kwwwwwwwkwwwwwgk',
    'kwwwwwwkwwwwwwgk',
    'kwwwwwkkkwwwwwgk',
    'kwwwwwkkkwwwwwgk',
    'kgggggggggggggk.',
    '.kkkkkkkkkkkkkk.',
    '................',
    '................',
  ],
  // Security: a brass padlock.
  security: [
    '................',
    '....kkkkkkkk....',
    '...kwwsssssgk...',
    '...kwskkkksgk...',
    '...kwsk..ksgk...',
    '...kwsk..ksgk...',
    '..kkkkkkkkkkkk..',
    '..kwwwwwwwwwok..',
    '..kwyyykkyyyok..',
    '..kwyyykkyyyok..',
    '..kwyyyykyyyok..',
    '..kwyyyykyyyok..',
    '..kwyyyyyyyyok..',
    '..koooooooooook.',
    '..kkkkkkkkkkkk..',
    '................',
  ],
  // Walkie-Talkie: a handset with an antenna, a red LED, a display and a grille.
  walkie: [
    '.....kk.........',
    '.....k..........',
    '.....k..........',
    '....kkkkkkkkk...',
    '....kwssssrgk...',
    '....kwkkkkkgk...',
    '...kkwkccckgk...',
    '..kgkwkkkkkgk...',
    '..kgkwsssssgk...',
    '..kgkwkkkkkgk...',
    '...kkwsssssgk...',
    '....kwkkkkkgk...',
    '....kwsssssgk...',
    '....kwkkkkkgk...',
    '....kgggggggk...',
    '....kkkkkkkkk...',
  ],
  // Triggers: a lightning bolt.
  triggers: [
    '........kkkkkk..',
    '.......kwyyyyk..',
    '......kwyyyyk...',
    '.....kwyyyyk....',
    '....kwyyyyk.....',
    '...kwyyyyykkkk..',
    '..kwyyyyyyyyyk..',
    '..kkkkkkyyyyok..',
    '.......kyyyok...',
    '......kyyyok....',
    '.....kyyyok.....',
    '....kyyyok......',
    '...kyyok........',
    '...kyok.........',
    '..kyk...........',
    '..kk............',
  ],
  // Desktop: a grey CRT monitor on its stand.
  desktop: [
    '................',
    '.kkkkkkkkkkkkkk.',
    '.kwwwwwwwwwwwgk.',
    '.kwgggggggggggk.',
    '.kwgcctttttttwgk',
    '.kwgcttttttttwgk',
    '.kwgtttttttttwgk',
    '.kwgtttttttttwgk',
    '.kwgtttttttttwgk',
    '.kwgwwwwwwwwwwgk',
    '.kwsssssssssslgk',
    '.kggggggggggggk.',
    '.kkkkkkkkkkkkkk.',
    '....kwsssssgk...',
    '...kkkkkkkkkk...',
    '................',
  ],
  // Apps: a program window.
  apps: [
    '................',
    'kkkkkkkkkkkkkkkk',
    'kwwwwwwwwwwwwwgk',
    'kwnwwwwnnnnssngk',
    'kwnnnnnnnnnnnngk',
    'kwssssssssssssgk',
    'kwwwwwwwwwwwwwgk',
    'kwwccccwgggggwgk',
    'kwwctttwwwwwwwgk',
    'kwwctttwggggwwgk',
    'kwwctttwwwwwwwgk',
    'kwwwwwwwwwwwwwgk',
    'kwwggggggggggwgk',
    'kggggggggggggggk',
    'kkkkkkkkkkkkkkkk',
    '................',
  ],
  // Files: a yellow folder.
  files: [
    '................',
    '................',
    '.kkkkk..........',
    'kwyyyyk.........',
    'kyyyyyykkkkkkkk.',
    'kwwwwwwwwwwwwwyk',
    'kwyyyyyyyyyyyyok',
    'kwyyyyyyyyyyyyok',
    'kwyyyyyyyyyyyyok',
    'kwyyyyyyyyyyyyok',
    'kwyyyyyyyyyyyyok',
    'kwyyyyyyyyyyyyok',
    'kooooooooooooook',
    'kkkkkkkkkkkkkkkk',
    '................',
    '................',
  ],
  // Memory: a RAM module (green board, two chips, gold contacts).
  memory: [
    '................',
    '................',
    '................',
    '.kkkkkkkkkkkkkk.',
    '.klllllllllllek.',
    '.klggggeeggggek.',
    '.klkkkkeekkkkek.',
    '.klkkkkeekkkkek.',
    '.klkkkkeekkkkek.',
    '.kleeeeeeeeeeek.',
    '.kyeyeyeyyeyeyk.',
    '.kyeyeyekkeyeyk.',
    '.kkkkkkkk.kkkkk.',
    '................',
    '................',
    '................',
  ],
  // Skills: a magic wand with a star.
  skills: [
    '..........k.....',
    '.........kyk....',
    '.........kyk....',
    '......kkkkykkkk.',
    '.......kywyyyk..',
    '........kyyyk...',
    '.......kyykyyk..',
    '......kykk.kyk..',
    '.....kwk....kk..',
    '....kwk.........',
    '...kwk..........',
    '..kwk...........',
    '.kkk............',
    'kkk.............',
    '................',
    '................',
  ],
  // Docs: a page with a folded corner and lines of text.
  docs: [
    '..kkkkkkkk......',
    '..kwwwwwwkk.....',
    '..kwwwwwwksk....',
    '..kwnnnnwkssk...',
    '..kwwwwwwkkkkk..',
    '..kwnnnnnnnwwk..',
    '..kwwwwwwwwwwkg.',
    '..kwnnnnnnnnwkg.',
    '..kwwwwwwwwwwkg.',
    '..kwnnnnnnwwwkg.',
    '..kwwwwwwwwwwkg.',
    '..kwnnnnnnnnwkg.',
    '..kwwwwwwwwwwkg.',
    '..kwwwwwwwwwwkg.',
    '..kkkkkkkkkkkkg.',
    '...gggggggggggg.',
  ],
  // Settings: a steel gear.
  settings: [
    '......kkkk......',
    '..kk..kwsk..kk..',
    '.kwsk.kwsk.kwsk.',
    '.kwssksssskssgk.',
    '..kwssskksssgk..',
    '..kwssk..kssgk..',
    'kkwsssk..ksssgkk',
    'kwsssk....ksssgk',
    'kwsssk....ksssgk',
    'kkwsssk..ksssgkk',
    '..kwssk..kssgk..',
    '..kwssskksssgk..',
    '.kwsgkggggkgggk.',
    '.kwgk.kwgk.kwgk.',
    '..kk..kwgk..kk..',
    '......kkkk......',
  ],
  // Terminal: a prompt window.
  terminal: [
    '................',
    'kkkkkkkkkkkkkkkk',
    'kwwwwwwwwwwwwwgk',
    'kwnwwwwnnnnnnngk',
    'kwnnnnnnnnnnnngk',
    'kwssssssssssssgk',
    'kwkkkkkkkkkkkkgk',
    'kwkkkkkkkkkkkkgk',
    'kwkskkkkkkkkkkgk',
    'kwkkskkkkkkkkkgk',
    'kwkskkkkkkkkkkgk',
    'kwkkkkssskkkkkgk',
    'kwkkkkkkkkkkkkgk',
    'kggggggggggggggk',
    'kkkkkkkkkkkkkkkk',
    '................',
  ],
  // Collapse the sidebar: a solid arrow pointing left.
  'sidebar-collapse': [
    '................',
    '................',
    '................',
    '......k.........',
    '.....kk.........',
    '....kkk.........',
    '...kkkkkkkkkkk..',
    '..kkkkkkkkkkkk..',
    '..kkkkkkkkkkkk..',
    '...kkkkkkkkkkk..',
    '....kkk.........',
    '.....kk.........',
    '......k.........',
    '................',
    '................',
    '................',
  ],
  // Expand the sidebar: the same arrow pointing right.
  'sidebar-expand': [
    '................',
    '................',
    '................',
    '.........k......',
    '.........kk.....',
    '.........kkk....',
    '..kkkkkkkkkkk...',
    '..kkkkkkkkkkkk..',
    '..kkkkkkkkkkkk..',
    '..kkkkkkkkkkk...',
    '.........kkk....',
    '.........kk.....',
    '.........k......',
    '................',
    '................',
    '................',
  ],
  // A closed tree branch: a boxed plus.
  'disclosure-closed': [
    '................',
    '................',
    '................',
    '...ggggggggg....',
    '...gwwwwwwwg....',
    '...gwwwkwwwg....',
    '...gwwwkwwwg....',
    '...gwkkkkkwg....',
    '...gwwwkwwwg....',
    '...gwwwkwwwg....',
    '...gwwwwwwwg....',
    '...ggggggggg....',
    '................',
    '................',
    '................',
    '................',
  ],
  // An open tree branch: a boxed minus.
  'disclosure-open': [
    '................',
    '................',
    '................',
    '...ggggggggg....',
    '...gwwwwwwwg....',
    '...gwwwwwwwg....',
    '...gwwwwwwwg....',
    '...gwkkkkkwg....',
    '...gwwwwwwwg....',
    '...gwwwwwwwg....',
    '...gwwwwwwwg....',
    '...ggggggggg....',
    '................',
    '................',
    '................',
    '................',
  ],
};

export interface PixelRun {
  fill: string;
  /** One path per colour: a 1px-high rectangle for every horizontal run. */
  d: string;
}

const cache = new Map<IconName, PixelRun[]>();

/** The icon's pixels as one path per colour, or null when it has no retro drawing. */
export function retroIconRuns(name: IconName): PixelRun[] | null {
  const rows = RETRO_ICON_ROWS[name];
  if (!rows) return null;
  const hit = cache.get(name);
  if (hit) return hit;
  const byColour = new Map<string, string[]>();
  rows.forEach((row, y) => {
    let x = 0;
    while (x < row.length) {
      const ch = row[x];
      let end = x + 1;
      while (end < row.length && row[end] === ch) end++;
      if (ch !== '.') {
        const fill = VGA[ch as VgaKey];
        const parts = byColour.get(fill) ?? [];
        parts.push(`M${x} ${y}h${end - x}v1h-${end - x}z`);
        byColour.set(fill, parts);
      }
      x = end;
    }
  });
  const runs = [...byColour].map(([fill, parts]) => ({ fill, d: parts.join('') }));
  cache.set(name, runs);
  return runs;
}
