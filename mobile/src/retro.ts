/**
 * The Retro skin's values (#1119): gray beveled chrome, navy title bars, one
 * teal primary action, square corners. The palette matches the dashboard's
 * [data-skin="retro"] block in charts/workspace/web/src/styles/tokens.css;
 * change them together. An original look: no OS assets, icons or fonts.
 *
 * retro.test.ts holds every text/surface pair to WCAG AA (4.5:1).
 */
import type { ThemeChrome, ThemeColors, ThemeGradients } from './theme';

export const retroPalette = {
  face: '#cbc8c0', // window face, the page
  face2: '#e6e3dc', // raised cards and buttons
  hi: '#ffffff', // bevel highlight
  lo: '#85827a', // bevel shadow
  dk: '#2b2a27', // frame
  edge: '#706d66', // hairlines, 3:1 on both faces
  ink: '#111111',
  ink2: '#3b3a36',
  navy: '#1b2a5e',
  navyInk: '#cdd6f2',
  teal: '#006b66', // primary fill
  tealText: '#004f4b', // teal as text
  tealTint: '#d7ebe8',
  amberInk: '#6e4a00',
  field: '#ffffff',
  field2: '#f3f1ec',
} as const;

const p = retroPalette;
const SUCCESS = '#1d5a27';
const DANGER = '#8a1616';
const INFO = '#1b4a9e';

export const retroColors: ThemeColors = {
  bg: p.face,
  bgElevated: p.face2,
  card: p.face2,
  cardHover: p.field2,
  surface2: p.field2,
  surface3: p.field,
  border: p.edge,
  borderStrong: p.dk,
  text: p.ink,
  textMuted: p.ink2,
  textFaint: p.ink2,
  accent: p.tealText,
  accentAlt: p.teal,
  accentSoft: p.tealTint,
  accentText: '#ffffff',
  success: SUCCESS,
  warning: p.amberInk,
  danger: DANGER,
  info: INFO,
  dangerSoft: 'rgba(138,22,22,0.06)',
  dangerBorder: 'rgba(138,22,22,0.45)',
  infoSoft: 'rgba(27,74,158,0.08)',
  infoBorder: 'rgba(27,74,158,0.45)',
  successBorder: 'rgba(29,90,39,0.45)', // success hairline (#1d5a27)
  running: INFO,
  waiting: p.amberInk,
  done: SUCCESS,
  error: DANGER,
  killed: p.ink2,
  termBg: '#12171f',
  termText: '#e8ebf1',
};

export const retroGradients: ThemeGradients = {
  primary: [p.teal, p.teal],
  header: [p.face2, p.face],
  brand: [p.teal, p.teal],
};

// A 1px frame plus inset highlight and shadow. The frame carries the shape on
// Android 9 and older, which cannot draw inset shadows.
const OUT = `inset 1px 1px 0px ${p.hi}, inset -1px -1px 0px ${p.lo}`;
const IN = `inset 1px 1px 0px ${p.lo}, inset -1px -1px 0px ${p.hi}`;

export const retroChrome: ThemeChrome = {
  raised: { borderWidth: 1, borderColor: p.dk, boxShadow: OUT },
  well: { borderWidth: 1, borderColor: p.edge, backgroundColor: p.field, boxShadow: IN },
  pressed: { boxShadow: IN },
  primary: {
    borderWidth: 1,
    borderColor: p.dk,
    boxShadow: 'inset 1px 1px 0px #7ccfc8, inset -1px -1px 0px #00403d',
  },
  titleBar: { backgroundColor: p.navy, borderBottomWidth: 1, borderBottomColor: p.dk },
  titleText: { color: '#ffffff' },
  titleSubtext: { color: p.navyInk },
  onTitleBar: {
    backgroundColor: p.face2,
    borderWidth: 1,
    borderColor: p.dk,
    boxShadow: OUT,
    paddingHorizontal: 6,
    paddingVertical: 4,
  },
};
