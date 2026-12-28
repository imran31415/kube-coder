import { signal } from '@preact/signals';
import {
  getPulls,
  pullErrorFrom,
  type ListedPull,
  type PullError,
  type PullList,
  type PullScope,
} from '../api/pulls';

/**
 * The Pull requests page's list. Kept here rather than in the page, so going
 * into one pull request and back shows the list at once instead of loading
 * it again from blank.
 */

export const pullScope = signal<PullScope>('ours');
/** The one repository to show, or '' for all of them. */
export const pullRepo = signal('');
/** The last answer for the chosen scope; null until the first one arrives. */
export const pullList = signal<PullList | null>(null);
/** Set when the list could not be loaded at all (offline, no GitHub login). */
export const pullListError = signal<PullError | null>(null);

let latest = 0;

/** Rejects on failure so a polling caller backs off; the error to show is
 *  already in `pullListError` by then. */
export async function loadPulls(fresh = false): Promise<void> {
  const mine = ++latest;
  try {
    const next = await getPulls(pullScope.value, fresh);
    // A slower, older request must not overwrite a newer one's answer
    // (the scope was switched while it was in flight).
    if (mine !== latest) return;
    pullList.value = next;
    pullListError.value = null;
  } catch (e) {
    if (mine === latest) pullListError.value = pullErrorFrom(e, 'pull requests');
    throw e;
  }
}

export function setPullScope(scope: PullScope): void {
  if (scope === pullScope.value) return;
  pullScope.value = scope;
  // The other scope's rows would be wrong here; show the placeholder.
  pullList.value = null;
  pullListError.value = null;
  void loadPulls().catch(() => {});
}

/** The listed pull request, when the list has it: its origin is only there. */
export function listedPull(repo: string, number: number): ListedPull | undefined {
  const wanted = repo.toLowerCase();
  for (const group of pullList.value?.groups ?? []) {
    const hit = group.pulls.find(
      (p) => p.number === number && p.repo.toLowerCase() === wanted,
    );
    if (hit) return hit;
  }
  return undefined;
}
