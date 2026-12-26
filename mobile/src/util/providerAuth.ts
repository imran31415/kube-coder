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
  /** The CLI sits on a sign-in menu or prompt: typing "continue" there picks
   *  an option, so a live Build is started again instead (#1142 review). */
  login_screen?: boolean;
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
  if (r.login_screen === true) out.login_screen = true;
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

/** How a sign-in was done, so it resolves only the cards it fixes: the
 *  in-page sign-in ('connect'), a saved key ('key', shared by every runtime
 *  that reads it), or "I've signed in" / a status flip ('provider'). A Claude
 *  subscription does not satisfy Ante, which needs the Anthropic KEY. */
export type SignInVia = 'connect' | 'key' | 'provider';

/** Where sign-in times persist across app restarts: AsyncStorage on the
 *  phone, a Map in tests. Injected so the node suite needs no RN renderer. */
export interface ProviderAuthStorage {
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
}
const STORE_KEY = 'kc.providerAuth.v1';
let storage: ProviderAuthStorage | null = null;

export function setProviderAuthStorage(s: ProviderAuthStorage | null): void {
  storage = s;
}

/** Read the stored sign-in times (timestamps and provider ids only). */
export async function loadProviderAuth(): Promise<void> {
  if (!storage) return;
  try {
    const raw = JSON.parse((await storage.getItem(STORE_KEY)) ?? '{}') as Record<string, unknown>;
    const next: Record<string, number> = { ...signedInAt };
    for (const [k, v] of Object.entries(raw)) if (typeof v === 'number' && v > (next[k] ?? 0)) next[k] = v;
    signedInAt = next;
    listeners.forEach((l) => l());
  } catch {
    // Unreadable: start fresh; a sign-in just asks again.
  }
}

export function noteSeen(a: ProviderAuth): void {
  if (typeof a.at === 'number' && a.at > latestSeen) latestSeen = a.at;
}

/** Stamped after every failure shown so far, so a phone clock behind the
 *  pod's still resolves what the user was looking at. */
export function markSignedIn(
  a: Pick<ProviderAuth, 'provider' | 'key_var' | 'connect'>,
  via: SignInVia = 'provider',
): void {
  const at = Math.max(nowSec(), latestSeen + 0.001);
  const next = { ...signedInAt };
  if (via === 'key' && a.key_var) next[`key:${a.key_var}`] = at;
  else if (via === 'connect' && a.connect) next[`connect:${a.connect}`] = at;
  else next[a.provider] = at;
  signedInAt = next;
  listeners.forEach((l) => l());
  if (storage) void storage.setItem(STORE_KEY, JSON.stringify(next)).catch(() => undefined);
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
): { fp: string; good: boolean; via: SignInVia } | null {
  if (subs && a.connect === 'claude' && typeof subs.claude_ready === 'boolean') {
    return { fp: String(subs.claude_ready), good: subs.claude_ready, via: 'connect' };
  }
  if (subs && a.connect === 'antigravity' && typeof subs.antigravity_ready === 'boolean') {
    return { fp: String(subs.antigravity_ready), good: subs.antigravity_ready, via: 'connect' };
  }
  if (subs && a.provider === 'codex') {
    const on = !!subs.subscriptions?.codex?.logged_in;
    return { fp: String(on), good: on, via: 'provider' };
  }
  if (keys && a.key_var && keys[a.key_var]) {
    const k = keys[a.key_var]!;
    return { fp: `${k.set}:${k.hint ?? ''}`, good: k.set, via: 'key' };
  }
  return null;
}

/* ── One notice per provider ─────────────────────────────────────────────── */

const LIVE = new Set(['running', 'waiting-for-input']);

/** A list row's refusal while the Build is still live, else undefined. A
 *  finished Build's refusal is history, not a sign-in to ask for. */
export function liveAuth(t: { status?: string; auth_required?: ProviderAuth }): ProviderAuth | undefined {
  return t.auth_required && LIVE.has(t.status ?? '') ? t.auth_required : undefined;
}

/** A Builds list's refusals grouped by provider, live and unresolved only:
 *  six Builds refused by one expired login are one notice ("6 Builds are
 *  waiting on it"), not six. */
export function refusedProviders<T extends { status?: string; auth_required?: ProviderAuth }>(
  list: T[],
): { auth: ProviderAuth; tasks: T[] }[] {
  const by = new Map<string, { auth: ProviderAuth; tasks: T[] }>();
  for (const t of list) {
    const a = liveAuth(t);
    if (!a || isResolved(a)) continue;
    noteSeen(a);
    const cur = by.get(a.provider);
    if (cur) cur.tasks.push(t);
    else by.set(a.provider, { auth: a, tasks: [t] });
  }
  return [...by.values()];
}

/* ── Retry ───────────────────────────────────────────────────────────────── */

export interface RetryTask {
  status?: string;
  prompt?: string;
  original_prompt?: string;
  workdir?: string;
  assistant?: string;
  auth_required?: ProviderAuth;
  worktree?: { slug?: string; source_workdir?: string } | null;
}

export type RetryPlan =
  | { kind: 'continue' }
  | {
      kind: 'new';
      /** End the live one first: it sits on a sign-in menu, and the new
       *  Build takes over its worktree. */
      end: boolean;
      input: { prompt: string; workdir?: string; assistant?: string; isolate?: boolean; worktree_slug?: string };
    };

/** How a refused Build is retried once signed in. A live one is nudged with
 *  "continue", unless its CLI sits on a sign-in menu, where typing picks an
 *  option (Codex's first-run menu starts a browser login the pod cannot
 *  finish). Then, or once it ended, the task runs again as a new Build: same
 *  prompt and assistant, same folder or worktree (placed as the server's own
 *  continue places it). */
export function retryPlan(t: RetryTask): RetryPlan {
  const live = LIVE.has(t.status ?? '');
  if (live && !t.auth_required?.login_screen) return { kind: 'continue' };
  const input: Extract<RetryPlan, { kind: 'new' }>['input'] = { prompt: t.original_prompt || t.prompt || '' };
  if (t.worktree?.slug && t.worktree.source_workdir) {
    input.workdir = t.worktree.source_workdir;
    input.isolate = true;
    input.worktree_slug = t.worktree.slug;
  } else if (t.workdir) {
    input.workdir = t.workdir;
  }
  if (t.assistant) input.assistant = t.assistant;
  return { kind: 'new', end: live, input };
}

/** Tests only. */
export function _resetProviderAuth(): void {
  storage = null;
  signedInAt = {};
  latestSeen = 0;
  listeners.clear();
}
