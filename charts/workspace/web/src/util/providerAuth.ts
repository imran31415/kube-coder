/**
 * "This assistant isn't signed in" (#1142): the payload the server attaches to
 * a chat error event (`auth`) and to a Build (`auth_required`), and the copy
 * every surface renders from it. One shape, built by the server's
 * provider_auth.py, so Chat, Builds, sub-agents and boards say the same thing.
 *
 * The payload never carries the CLI's own text (some CLIs echo the rejected
 * key back): only which provider, why, and where it is fixed.
 */

export type AuthReason = 'signed_out' | 'expired' | 'invalid_key' | 'no_credits';
export type AuthFixPlace = 'settings' | 'terminal' | 'admin';

export interface ProviderAuth {
  /** Runtime id from runtimes.py, e.g. `claude`, `opencode-openrouter`. */
  provider: string;
  /** Short display name, e.g. "Claude", "OpenRouter". */
  label: string;
  reason: AuthReason;
  fixable_in: AuthFixPlace;
  /** runtimes.py `auth_help`: the one source of setup copy. */
  help?: string;
  /** An in-page sign-in flow exists for this provider. */
  connect?: 'claude' | 'antigravity';
  /** The Settings key that fixes it, e.g. `OPENROUTER_API_KEY`. */
  key_var?: string;
  /** The terminal command that fixes it, e.g. `codex login --device-auth`. */
  command?: string;
  /** Unix seconds the failure was seen; a sign-in after this resolves it. */
  at?: number;
  /** The CLI sits on a sign-in menu or prompt. Typing "continue" there picks
   *  an option (Codex's first-run menu starts a browser login), so a live
   *  Build is retried as a new one instead. */
  login_screen?: boolean;
}

/** Build statuses a refusal is current in for lists, badges and toasts: the
 *  Build is still waiting on it. An errored Build keeps its card on its own
 *  page; completed, killed and parked ones keep nothing (the server drops it). */
const LIVE = new Set(['running', 'waiting-for-input']);

/** A list row's refusal when the Build is still live, else undefined. */
export function liveAuth(t: { status?: string; auth_required?: ProviderAuth }): ProviderAuth | undefined {
  return t.auth_required && LIVE.has(t.status ?? '') ? t.auth_required : undefined;
}

const REASONS: readonly AuthReason[] = ['signed_out', 'expired', 'invalid_key', 'no_credits'];
const PLACES: readonly AuthFixPlace[] = ['settings', 'terminal', 'admin'];

const str = (v: unknown) => (typeof v === 'string' && v ? v : undefined);

/** A server payload, or undefined when it is absent or malformed. */
export function coerceProviderAuth(raw: unknown, at?: number): ProviderAuth | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const r = raw as Record<string, unknown>;
  const provider = str(r.provider);
  if (!provider) return undefined;
  const connect = r.connect === 'claude' || r.connect === 'antigravity' ? r.connect : undefined;
  const out: ProviderAuth = {
    provider,
    label: str(r.label) ?? provider,
    reason: REASONS.includes(r.reason as AuthReason) ? (r.reason as AuthReason) : 'signed_out',
    fixable_in: PLACES.includes(r.fixable_in as AuthFixPlace) ? (r.fixable_in as AuthFixPlace) : 'settings',
  };
  if (str(r.help)) out.help = str(r.help);
  if (connect) out.connect = connect;
  if (str(r.key_var)) out.key_var = str(r.key_var);
  if (str(r.command)) out.command = str(r.command);
  if (r.login_screen === true) out.login_screen = true;
  const when = typeof r.at === 'number' ? r.at : at;
  if (typeof when === 'number') out.at = when;
  return out;
}

/** The card's one-line headline, e.g. "Claude needs you to sign in again
 *  (your subscription login expired)." */
export function authHeadline(a: ProviderAuth): string {
  switch (a.reason) {
    case 'expired':
      return `${a.label} needs you to sign in again (your ${a.provider === 'claude' ? 'subscription ' : ''}login expired).`;
    case 'invalid_key':
      return `${a.label} rejected its credentials (the API key or sign-in is no longer valid).`;
    case 'no_credits':
      return `${a.label} is out of credits on this account.`;
    default:
      return `${a.label} isn't signed in, so it can't run.`;
  }
}

/** The primary action's label. */
export function signInLabel(a: ProviderAuth): string {
  if (a.connect) return `Sign in to ${a.label}`;
  if (a.key_var) return `Add ${a.label} API key`;
  if (a.fixable_in === 'terminal') return 'Open terminal';
  return 'Provider settings';
}

/** Settings deep link with the provider's row pre-selected. */
export function providerSettingsHref(a: ProviderAuth): string {
  return `/settings/providers?provider=${encodeURIComponent(a.key_var || a.provider)}#providers`;
}

/** A short label for a list badge, e.g. "Sign in to Claude". */
export function authBadgeLabel(a: ProviderAuth): string {
  return a.reason === 'no_credits' ? `${a.label}: no credits` : `Sign in to ${a.label}`;
}
