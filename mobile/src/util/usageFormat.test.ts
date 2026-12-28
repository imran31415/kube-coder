import { describe, expect, it } from 'vitest';
import type { UsageProvider, UsageWindow } from '../api/usageTypes';
import {
  formatDuration,
  formatMoney,
  formatPercent,
  formatTokens,
  isShown,
  lockedLine,
  peakUsed,
  providerTone,
  resetsIn,
  sortProviders,
  sourceLine,
  spendLine,
  unlockAt,
  windowTone,
} from './usageFormat';

function mkWindow(over: Partial<UsageWindow> = {}): UsageWindow {
  return {
    name: '5-hour',
    scope: 'all models',
    used_percent: 30,
    resets_at: null,
    window_minutes: 300,
    locked: false,
    note: '',
    ...over,
  };
}

function mkProvider(over: Partial<UsageProvider> = {}): UsageProvider {
  return {
    provider: 'claude',
    label: 'Claude subscription',
    state: 'ok',
    plan: null,
    checked_at: '2026-12-28T12:00:00Z',
    windows: [],
    balances: [],
    own_spend: null,
    source: 'provider',
    as_of: null,
    message: '',
    locked: false,
    in_use: false,
    console_url: null,
    ...over,
  };
}

const NOW = Date.parse('2026-12-28T12:00:00Z');
const inMs = (ms: number) => new Date(NOW + ms).toISOString();

describe('formatPercent', () => {
  it('rounds, shows a sliver as <1%, and a missing number as a dash', () => {
    expect(formatPercent(30.4)).toBe('30%');
    expect(formatPercent(61.6)).toBe('62%');
    expect(formatPercent(0)).toBe('0%');
    expect(formatPercent(0.3)).toBe('<1%');
    expect(formatPercent(104)).toBe('104%');
    expect(formatPercent(null)).toBe('—');
    expect(formatPercent(Number.NaN)).toBe('—');
  });
});

describe('resetsIn', () => {
  it('says how long until the window resets', () => {
    expect(resetsIn(inMs((2 * 60 + 14) * 60_000), NOW)).toBe('resets in 2h 14m');
    expect(resetsIn(inMs(45 * 60_000), NOW)).toBe('resets in 45m');
    expect(resetsIn(inMs(20_000), NOW)).toBe('resets in 1m');
    expect(resetsIn(inMs(3 * 86_400_000 + 5 * 3_600_000), NOW)).toBe('resets in 3d 5h');
    expect(resetsIn(inMs(2 * 3_600_000), NOW)).toBe('resets in 2h');
  });

  it('a time already passed resets now; an unknown one says nothing', () => {
    expect(resetsIn(inMs(-1000), NOW)).toBe('resets now');
    expect(resetsIn(null, NOW)).toBe('');
    expect(resetsIn('not a date', NOW)).toBe('');
  });

  it('formatDuration never shows zero minutes', () => {
    expect(formatDuration(1)).toBe('1m');
    expect(formatDuration(0)).toBe('now');
  });
});

describe('formatMoney and formatTokens', () => {
  it('writes the currency the provider gave', () => {
    expect(formatMoney(7.42, 'USD')).toBe('$7.42');
    expect(formatMoney(110, 'CNY')).toBe('CN¥110.00');
    expect(formatMoney(2.5)).toBe('$2.50');
    expect(formatMoney(null, 'USD')).toBe('—');
  });

  it('a code Intl does not know is written after the number', () => {
    expect(formatMoney(3, 'NOTACODE')).toBe('3.00 NOTACODE');
  });

  it('shortens token counts', () => {
    expect(formatTokens(18_400_000)).toBe('18.4M tokens');
    expect(formatTokens(2_000_000)).toBe('2M tokens');
    expect(formatTokens(1_250)).toBe('1.3k tokens');
    expect(formatTokens(950)).toBe('950 tokens');
  });

  it('spendLine leaves out what is unknown', () => {
    expect(spendLine({ usd: 48.12, tokens: 18_400_000, days: 7 })).toBe(
      '$48.12 · 18.4M tokens in the last 7 days',
    );
    expect(spendLine({ usd: null, tokens: 500, days: 1 })).toBe('500 tokens in the last 1 day');
  });
});

describe('tones', () => {
  it('a window warns at 80% and is full at 100% or when locked', () => {
    expect(windowTone(mkWindow({ used_percent: 79.9 }))).toBe('ok');
    expect(windowTone(mkWindow({ used_percent: 80 }))).toBe('warn');
    expect(windowTone(mkWindow({ used_percent: 100 }))).toBe('danger');
    expect(windowTone(mkWindow({ used_percent: 12, locked: true }))).toBe('danger');
    expect(windowTone(mkWindow({ used_percent: null }))).toBe('none');
  });

  it('a card takes its fullest window, and only when it has numbers', () => {
    const p = mkProvider({ windows: [mkWindow({ used_percent: 30 }), mkWindow({ used_percent: 85 })] });
    expect(providerTone(p)).toBe('warn');
    expect(providerTone(mkProvider({ locked: true }))).toBe('danger');
    expect(providerTone(mkProvider({ state: 'error', windows: p.windows }))).toBe('none');
    expect(providerTone(mkProvider())).toBe('none');
  });

  it('peakUsed counts a locked window as full', () => {
    expect(peakUsed(mkProvider({ windows: [mkWindow({ used_percent: 5, locked: true })] }))).toBe(100);
    expect(peakUsed(mkProvider({ windows: [mkWindow({ used_percent: null })] }))).toBeNull();
  });
});

describe('sortProviders', () => {
  it('puts the most-used first, then cards without a percentage, then not connected', () => {
    const list = [
      mkProvider({ provider: 'gemini', state: 'unsupported' }),
      mkProvider({ provider: 'deepseek', state: 'not_connected' }),
      mkProvider({ provider: 'claude', windows: [mkWindow({ used_percent: 30 }), mkWindow({ used_percent: 62 })] }),
      mkProvider({ provider: 'openrouter', balances: [{ label: 'x', kind: 'remaining', amount: 1, limit: null, currency: 'USD' }] }),
      mkProvider({ provider: 'codex', windows: [mkWindow({ used_percent: 85 })] }),
      mkProvider({ provider: 'anthropic_api', state: 'not_connected' }),
    ];
    expect(sortProviders(list).map((p) => p.provider)).toEqual([
      'codex',
      'claude',
      'gemini',
      'openrouter',
      'deepseek',
      'anthropic_api',
    ]);
  });

  it('keeps the server order for ties, so a poll does not reshuffle', () => {
    const a = mkProvider({ provider: 'a', windows: [mkWindow({ used_percent: 10 })] });
    const b = mkProvider({ provider: 'b', windows: [mkWindow({ used_percent: 10 })] });
    expect(sortProviders([a, b]).map((p) => p.provider)).toEqual(['a', 'b']);
    expect(sortProviders([b, a]).map((p) => p.provider)).toEqual(['b', 'a']);
  });

  it('a not-connected account is always collapsed, whatever in_use says', () => {
    expect(isShown(mkProvider({ state: 'not_connected', in_use: true }))).toBe(false);
    expect(isShown(mkProvider({ state: 'not_connected' }))).toBe(false);
    expect(isShown(mkProvider({ state: 'unsupported' }))).toBe(true);
  });
});

describe('sourceLine and lockedLine', () => {
  it('names where the numbers came from', () => {
    expect(sourceLine(mkProvider(), NOW)).toBe('from Anthropic');
    expect(sourceLine(mkProvider({ provider: 'openrouter' }), NOW)).toBe('from OpenRouter');
    expect(sourceLine(mkProvider({ source: 'kubecoder' }), NOW)).toBe('KubeCoder estimate');
    expect(sourceLine(mkProvider({ source: null }), NOW)).toBe('');
    const run = sourceLine(mkProvider({ provider: 'codex', source: 'last_run', as_of: inMs(-60_000) }), NOW);
    expect(run).toMatch(/^from the last Codex run at \d/);
    expect(sourceLine(mkProvider({ source: 'last_run' }), NOW)).toBe('from the last Codex run');
  });

  it('says when a full account can run again', () => {
    const later = inMs(52 * 60_000);
    const p = mkProvider({
      windows: [
        mkWindow({ used_percent: 100, resets_at: later }),
        mkWindow({ used_percent: 100, resets_at: inMs(86_400_000) }),
        mkWindow({ used_percent: 40, resets_at: inMs(60_000) }),
      ],
    });
    expect(unlockAt(p)).toBe(later);
    expect(lockedLine(p, NOW)).toMatch(/^Agents on this account will stop until .+ \(resets in 52m\)\.$/);
    expect(lockedLine(mkProvider({ locked: true }), NOW)).toBe(
      'Agents on this account will stop until the limit resets.',
    );
  });
});
