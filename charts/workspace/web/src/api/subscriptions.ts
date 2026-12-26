import { apiGet, apiPost, apiDelete } from './client';

// Subscription-based CLI logins (Claude Max/Pro OAuth, Codex ChatGPT OAuth,
// Antigravity Google sign-in), surfaced alongside the pasted API keys in
// Settings. Read-only status + logout; the server never returns any token
// material (see server.py SubscriptionStatusManager.public_view).
export type SubscriptionProvider = 'claude' | 'codex' | 'antigravity';

export interface SubscriptionStatus {
  logged_in: boolean;
  /** 'subscription' (OAuth), 'api_key' (Codex logged in with an OpenAI key),
   *  or 'google' (Antigravity's Google sign-in). */
  kind?: 'subscription' | 'api_key' | 'google';
  /** Human-ish plan label — Claude: "max"/"pro"; Codex: "ChatGPT". */
  plan?: string;
  /** Epoch millis the OAuth token expires; null when unknown. Claude only. */
  expires_at?: number | null;
  expired?: boolean;
  /** Claude: the CLI can renew the access token by itself, so an expired
   *  one is routine. False means only a new sign-in fixes it (#1142). */
  refreshable?: boolean;
  /** True when a pasted key (ANTHROPIC_API_KEY / GEMINI_API_KEY) overrides the
   *  sign-in. */
  overridden_by_key?: boolean;
  /** Codex/Antigravity: false when the CLI isn't present in this image. */
  available?: boolean;
  /** Antigravity: a GEMINI_API_KEY is configured (agy uses the Gemini API). */
  api_key?: boolean;
  /** Antigravity: false — agy has no headless sign-out. */
  can_logout?: boolean;
  /** Antigravity: the sign-in state could not be determined. */
  unknown?: boolean;
}

/** Claude and Codex are always reported; Antigravity only by servers that
 *  know about it (#958). */
export type SubscriptionsView = Record<'claude' | 'codex', SubscriptionStatus> & {
  antigravity?: SubscriptionStatus;
};

export const getSubscriptions = () =>
  apiGet<{
    subscriptions: SubscriptionsView;
    claude_ready: boolean;
    /** Gemini key OR Google sign-in (#958). Absent on older servers. */
    antigravity_ready?: boolean;
  }>('/api/subscriptions');

export const logoutSubscription = (provider: SubscriptionProvider) =>
  apiDelete<{ ok: true }>(`/api/subscriptions/${provider}`);

// Browser-less "connect your account" flows. The server drives the agent CLI's
// own login (`claude auth login`, `agy` Google sign-in) in a background
// session; the browser only ever sees the public sign-in URL and posts back
// the one-time authorization code — no token material crosses the API.

/** Sign-in URL to open in the user's own browser (paste-code OAuth flow). */
export interface AgentConnectStart {
  url: string;
  in_progress: boolean;
}

/** Poll result: connected carries the refreshed subscription view. */
export interface AgentConnectPoll {
  connected: boolean;
  in_progress: boolean;
  state?: string;
  error?: string;
  subscriptions?: SubscriptionsView;
}

export type ClaudeConnectStart = AgentConnectStart;

export interface ClaudeConnectPoll extends AgentConnectPoll {
  /** Whether a spawned Claude session now has a working credential (#494). */
  claude_ready?: boolean;
}

export const startClaudeConnect = () =>
  apiPost<ClaudeConnectStart>('/api/subscriptions/claude/login/start');

export const submitClaudeConnectCode = (code: string) =>
  apiPost<{ ok: true }>('/api/subscriptions/claude/login/code', { code });

export const pollClaudeConnect = () =>
  apiPost<ClaudeConnectPoll>('/api/subscriptions/claude/login/poll');

export const cancelClaudeConnect = () =>
  apiPost<{ ok: true }>('/api/subscriptions/claude/login/cancel');

// Antigravity Google sign-in (#958). Same four steps as Claude; the Google
// page ends on antigravity.google showing a code — the server accepts either
// that code or the full URL of the page.

export const startAntigravityConnect = () =>
  apiPost<AgentConnectStart>('/api/subscriptions/antigravity/login/start');

export const submitAntigravityConnectCode = (code: string) =>
  apiPost<{ ok: true }>('/api/subscriptions/antigravity/login/code', { code });

export const pollAntigravityConnect = () =>
  apiPost<AgentConnectPoll>('/api/subscriptions/antigravity/login/poll');

export const cancelAntigravityConnect = () =>
  apiPost<{ ok: true }>('/api/subscriptions/antigravity/login/cancel');
