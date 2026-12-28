/**
 * Demo-mode Usage (#1164): a Claude subscription with an active 5-hour
 * window and a busy week, Codex as of its last run, OpenRouter credits,
 * Gemini with no usage API, and one provider that is not connected. The
 * same mix as the server's `usage_limits.demo_payload`, so the public demo
 * and the on-device demo tell one story.
 */
import type { UsageLimits, UsageWindow } from '../api/usageTypes';

const iso = (ms: number) => new Date(ms).toISOString();
const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

function win(name: string, scope: string, used: number, resetsAt: number, minutes: number): UsageWindow {
  return { name, scope, used_percent: used, resets_at: iso(resetsAt), window_minutes: minutes, locked: false, note: '' };
}

export function mockUsageLimits(now = Date.now()): UsageLimits {
  const at = iso(now);
  const base = {
    checked_at: at,
    balances: [],
    own_spend: null,
    as_of: null,
    message: '',
    locked: false,
    in_use: false,
    console_url: null,
  };
  return {
    checked_at: at,
    refresh_in: 0,
    spend_days: 7,
    providers: [
      {
        ...base,
        provider: 'claude',
        label: 'Claude subscription',
        state: 'ok',
        plan: 'Max 5x',
        source: 'provider',
        in_use: true,
        console_url: 'https://claude.ai/settings/usage',
        windows: [
          win('5-hour', 'all models', 30, now + 2 * HOUR + 14 * MIN, 300),
          win('Weekly', 'all models', 62, now + 3 * DAY + 5 * HOUR, 10080),
          win('Weekly', 'Opus', 12, now + 3 * DAY + 5 * HOUR, 10080),
        ],
        own_spend: { usd: 48.12, tokens: 18_400_000, days: 7 },
      },
      {
        ...base,
        provider: 'codex',
        label: 'Codex (ChatGPT plan)',
        state: 'ok',
        plan: 'Plus',
        source: 'last_run',
        as_of: iso(now - 40 * MIN),
        in_use: true,
        windows: [
          win('5-hour', 'all models', 85, now + 52 * MIN, 300),
          win('Weekly', 'all models', 41, now + 5 * DAY, 10080),
        ],
      },
      {
        ...base,
        provider: 'openrouter',
        label: 'OpenRouter',
        state: 'ok',
        plan: 'Pay as you go',
        source: 'provider',
        windows: [],
        balances: [{ label: 'Credits left', kind: 'remaining', amount: 7.42, limit: 20, currency: 'USD' }],
        own_spend: { usd: 3.1, tokens: 1_200_000, days: 7 },
      },
      {
        ...base,
        provider: 'gemini',
        label: 'Gemini API key',
        state: 'unsupported',
        plan: null,
        source: 'kubecoder',
        windows: [],
        message: "Google doesn't report usage for Gemini API keys.",
        console_url: 'https://aistudio.google.com/usage',
      },
      {
        ...base,
        provider: 'deepseek',
        label: 'DeepSeek',
        state: 'not_connected',
        plan: null,
        source: null,
        windows: [],
        message: 'No key for this provider in this workspace.',
      },
    ],
  };
}
