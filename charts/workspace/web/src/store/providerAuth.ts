import { signal } from '@preact/signals';
import { getSubscriptions } from '../api/subscriptions';
import { listProviderKeys, type ProviderKeysView } from '../api/providerKeys';
import { pushToast } from './ui';
import { refreshClaudeReady } from './claude';
import { authHeadline, type ProviderAuth } from '../util/providerAuth';

/**
 * Which providers have been signed in to, and when (#1142).
 *
 * Every sign-in card reads this, so ONE sign-in clears every open card for
 * that provider: the chat turn, each Build's banner and each list badge.
 * Keys: the provider id, `key:<VAR>` (two runtimes share DEEPSEEK_API_KEY) and
 * `connect:<flow>`. Values: unix seconds. A failure seen before the sign-in
 * is resolved by it; a failure after it is a new one.
 */
export const signedInAt = signal<Record<string, number>>({});

const nowSec = () => Date.now() / 1000;
/** Newest failure time any card has shown. A sign-in is stamped after it, so
 *  a browser clock behind the pod's cannot leave a card unresolved. */
let latestSeen = 0;

function noteSeen(a: ProviderAuth) {
  if (typeof a.at === 'number' && a.at > latestSeen) latestSeen = a.at;
}

export function markSignedIn(a: Pick<ProviderAuth, 'provider' | 'key_var' | 'connect'>): void {
  const at = Math.max(nowSec(), latestSeen + 0.001);
  const next = { ...signedInAt.value, [a.provider]: at };
  if (a.key_var) next[`key:${a.key_var}`] = at;
  if (a.connect) next[`connect:${a.connect}`] = at;
  signedInAt.value = next;
  // The Claude/Antigravity readiness gates elsewhere re-probe too.
  void refreshClaudeReady();
}

export function isResolved(a: ProviderAuth, map: Record<string, number> = signedInAt.value): boolean {
  const t = Math.max(
    map[a.provider] ?? 0,
    a.key_var ? map[`key:${a.key_var}`] ?? 0 : 0,
    a.connect ? map[`connect:${a.connect}`] ?? 0 : 0,
  );
  return t > 0 && t >= (a.at ?? 0);
}

/* ── Watching for a sign-in done elsewhere ────────────────────────────────
 * A user may sign in from the terminal (`codex login`), from Settings in
 * another tab, or from a phone. While a card is open, one shared poll reads
 * the masked status and resolves the card when the provider's state FLIPS:
 * from not-signed-in to signed-in, or to a different saved key. A state that
 * was already "signed in" when the card opened (an expiry the status view
 * cannot see) never resolves on its own; the card's own flow or "I've signed
 * in" does.
 */

const POLL_MS = 4000;
const watched = new Map<string, { auth: ProviderAuth; count: number }>();
const baseline = new Map<string, string>();
let timer: ReturnType<typeof setInterval> | null = null;

type Subs = Awaited<ReturnType<typeof getSubscriptions>>;

/** The provider's credential state as a comparable string, plus whether that
 *  state is "signed in". null when the status view cannot see it. */
export function credentialState(
  a: ProviderAuth,
  subs: Subs | null,
  keys: ProviderKeysView | null,
): { fp: string; good: boolean } | null {
  if (subs && a.connect === 'claude') return { fp: String(subs.claude_ready), good: !!subs.claude_ready };
  if (subs && a.connect === 'antigravity' && typeof subs.antigravity_ready === 'boolean') {
    return { fp: String(subs.antigravity_ready), good: subs.antigravity_ready };
  }
  if (subs && a.provider === 'codex') {
    const on = !!subs.subscriptions?.codex?.logged_in;
    return { fp: String(on), good: on };
  }
  if (keys && a.key_var) {
    const k = keys[a.key_var as keyof ProviderKeysView];
    if (k) return { fp: `${k.set}:${k.hint}`, good: k.set };
  }
  return null;
}

export async function pollOnce(): Promise<void> {
  const auths = [...watched.values()].map((w) => w.auth);
  if (!auths.length) return;
  const needSubs = auths.some((a) => a.connect || a.provider === 'codex');
  const needKeys = auths.some((a) => a.key_var);
  const [subs, keys] = await Promise.all([
    needSubs ? getSubscriptions().catch(() => null) : Promise.resolve(null),
    needKeys ? listProviderKeys().then((r) => r.providers).catch(() => null) : Promise.resolve(null),
  ]);
  for (const a of auths) {
    const st = credentialState(a, subs, keys);
    if (!st) continue;
    const prev = baseline.get(a.provider);
    baseline.set(a.provider, st.fp);
    if (prev !== undefined && prev !== st.fp && st.good && !isResolved(a)) markSignedIn(a);
  }
}

/** Keep `a`'s provider under watch while a card shows it. Returns the release. */
export function watchProvider(a: ProviderAuth): () => void {
  noteSeen(a);
  const w = watched.get(a.provider);
  if (w) {
    w.count += 1;
    if ((a.at ?? 0) > (w.auth.at ?? 0)) w.auth = a;
  } else {
    watched.set(a.provider, { auth: a, count: 1 });
  }
  if (!timer) {
    timer = setInterval(() => void pollOnce(), POLL_MS);
    void pollOnce();
  }
  return () => {
    const cur = watched.get(a.provider);
    if (cur && --cur.count <= 0) {
      watched.delete(a.provider);
      baseline.delete(a.provider);
    }
    if (!watched.size && timer) {
      clearInterval(timer);
      timer = null;
    }
  };
}

/* ── One toast per provider ───────────────────────────────────────────────
 * Six Builds hitting one expired login give one toast, not six. A provider is
 * toasted again only for a failure after it was signed in to.
 */
const toastedAt = new Map<string, number>();

export function announceAuth(a: ProviderAuth, affected = 1): boolean {
  noteSeen(a);
  if (isResolved(a)) return false;
  const prev = toastedAt.get(a.provider);
  if (prev !== undefined && !((signedInAt.value[a.provider] ?? 0) >= prev)) return false;
  toastedAt.set(a.provider, Math.max(a.at ?? 0, nowSec()));
  const tail = affected > 1 ? ` ${affected} Builds are waiting on it.` : ' Open the Build to sign in.';
  pushToast(authHeadline(a) + tail, { kind: 'warn', ttl: 9000 });
  return true;
}

/** Group a task list's refusals by provider and toast each provider once. */
export function announceTaskAuth(list: { auth_required?: ProviderAuth }[]): void {
  const byProvider = new Map<string, { auth: ProviderAuth; n: number }>();
  for (const t of list) {
    const a = t.auth_required;
    if (!a || isResolved(a)) continue;
    const cur = byProvider.get(a.provider);
    if (cur) cur.n += 1;
    else byProvider.set(a.provider, { auth: a, n: 1 });
  }
  for (const { auth, n } of byProvider.values()) announceAuth(auth, n);
}

/** Tests only. */
export function _resetProviderAuth(): void {
  signedInAt.value = {};
  latestSeen = 0;
  watched.clear();
  baseline.clear();
  toastedAt.clear();
  if (timer) clearInterval(timer);
  timer = null;
}
