/**
 * "This assistant isn't signed in" (#1142), for the app. Mirrors the web's
 * util/providerAuth.ts + store/providerAuth.ts: the server's masked payload
 * (provider, reason, where it is fixed; never the CLI's text), the copy every
 * card says, and which providers have been signed in to since.
 *
 * One sign-in clears every card for that provider: the chat turn, each
 * Build's card and each list badge read `isResolved` from here.
 */
import { useSyncExternalStore } from 'react';

export type AuthReason = 'signed_out' | 'expired' | 'invalid_key' | 'no_credits';
export type AuthFixPlace = 'settings' | 'terminal' | 'admin';

export interface ProviderAuth {
  provider: string;
  label: string;
  reason: AuthReason;
  fixable_in: AuthFixPlace;
  help?: string;
  connect?: 'claude' | 'antigravity';
  key_var?: string;
  command?: string;
  /** Unix seconds the failure was seen. */
  at?: number;
}

const REASONS: readonly AuthReason[] = ['signed_out', 'expired', 'invalid_key', 'no_credits'];
const PLACES: readonly AuthFixPlace[] = ['settings', 'terminal', 'admin'];
const str = (v: unknown) => (typeof v === 'string' && v ? v : undefined);

export function coerceProviderAuth(raw: unknown, at?: number): ProviderAuth | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const r = raw as Record<string, unknown>;
  const provider = str(r.provider);
  if (!provider) return undefined;
  const out: ProviderAuth = {
    provider,
    label: str(r.label) ?? provider,
    reason: REASONS.includes(r.reason as AuthReason) ? (r.reason as AuthReason) : 'signed_out',
    fixable_in: PLACES.includes(r.fixable_in as AuthFixPlace) ? (r.fixable_in as AuthFixPlace) : 'settings',
  };
  if (str(r.help)) out.help = str(r.help);
  if (r.connect === 'claude' || r.connect === 'antigravity') out.connect = r.connect;
  if (str(r.key_var)) out.key_var = str(r.key_var);
  if (str(r.command)) out.command = str(r.command);
  const when = typeof r.at === 'number' ? r.at : at;
  if (typeof when === 'number') out.at = when;
  return out;
}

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

export function signInLabel(a: ProviderAuth): string {
  if (a.connect) return `Sign in to ${a.label}`;
  if (a.key_var) return `Add ${a.label} API key`;
  if (a.fixable_in === 'terminal') return 'Open terminal';
  return 'Provider settings';
}

export function authBadgeLabel(a: ProviderAuth): string {
  return a.reason === 'no_credits' ? `${a.label}: no credits` : `Sign in to ${a.label}`;
}

const KEY_LABELS: Record<string, string> = {
  ANTHROPIC_API_KEY: 'Anthropic API key',
  GEMINI_API_KEY: 'Gemini API key',
};
export const keyLabel = (a: ProviderAuth) => KEY_LABELS[a.key_var ?? ''] ?? `${a.label} API key`;

/* ── Sign-in state ────────────────────────────────────────────────────────── */

let signedInAt: Record<string, number> = {};
let latestSeen = 0;
const listeners = new Set<() => void>();
const nowSec = () => Date.now() / 1000;

export function noteSeen(a: ProviderAuth): void {
  if (typeof a.at === 'number' && a.at > latestSeen) latestSeen = a.at;
}

/** Stamped after every failure shown so far, so a phone clock behind the
 *  pod's still resolves what the user was looking at. */
export function markSignedIn(a: Pick<ProviderAuth, 'provider' | 'key_var' | 'connect'>): void {
  const at = Math.max(nowSec(), latestSeen + 0.001);
  const next = { ...signedInAt, [a.provider]: at };
  if (a.key_var) next[`key:${a.key_var}`] = at;
  if (a.connect) next[`connect:${a.connect}`] = at;
  signedInAt = next;
  listeners.forEach((l) => l());
}

export function isResolved(a: ProviderAuth, map: Record<string, number> = signedInAt): boolean {
  const t = Math.max(
    map[a.provider] ?? 0,
    a.key_var ? map[`key:${a.key_var}`] ?? 0 : 0,
    a.connect ? map[`connect:${a.connect}`] ?? 0 : 0,
  );
  return t > 0 && t >= (a.at ?? 0);
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => { listeners.delete(l); };
}

/** Re-render when any sign-in is recorded; returns the current map. */
export function useSignedIn(): Record<string, number> {
  return useSyncExternalStore(subscribe, () => signedInAt, () => signedInAt);
}

/** The provider's masked credential state, for spotting a sign-in done
 *  elsewhere (terminal, Settings, the web). null when it cannot be seen. */
export function credentialState(
  a: ProviderAuth,
  subs: { claude_ready?: boolean; antigravity_ready?: boolean; subscriptions?: Record<string, { logged_in?: boolean } | undefined> } | null,
  keys: Record<string, { set: boolean; hint?: string } | undefined> | null,
): { fp: string; good: boolean } | null {
  if (subs && a.connect === 'claude' && typeof subs.claude_ready === 'boolean') {
    return { fp: String(subs.claude_ready), good: subs.claude_ready };
  }
  if (subs && a.connect === 'antigravity' && typeof subs.antigravity_ready === 'boolean') {
    return { fp: String(subs.antigravity_ready), good: subs.antigravity_ready };
  }
  if (subs && a.provider === 'codex') {
    const on = !!subs.subscriptions?.codex?.logged_in;
    return { fp: String(on), good: on };
  }
  if (keys && a.key_var && keys[a.key_var]) {
    const k = keys[a.key_var]!;
    return { fp: `${k.set}:${k.hint ?? ''}`, good: k.set };
  }
  return null;
}

/* ── One notice per provider ─────────────────────────────────────────────── */

/** A Builds list's refusals grouped by provider, unresolved only, newest
 *  failure first in each group: six Builds refused by one expired login are
 *  one notice ("6 Builds are waiting on it"), not six. */
export function refusedProviders<T extends { auth_required?: ProviderAuth }>(
  list: T[],
): { auth: ProviderAuth; tasks: T[] }[] {
  const by = new Map<string, { auth: ProviderAuth; tasks: T[] }>();
  for (const t of list) {
    const a = t.auth_required;
    if (!a || isResolved(a)) continue;
    noteSeen(a);
    const cur = by.get(a.provider);
    if (cur) cur.tasks.push(t);
    else by.set(a.provider, { auth: a, tasks: [t] });
  }
  return [...by.values()];
}

/** Tests only. */
export function _resetProviderAuth(): void {
  signedInAt = {};
  latestSeen = 0;
  listeners.clear();
}
