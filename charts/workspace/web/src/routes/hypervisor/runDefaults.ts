/**
 * Smart run defaults for the phone settings sheet.
 *
 * Everything here is derived from the user's OWN chat list (the threads the
 * server already returns): which models they actually use, which projects they
 * actually work in, and what their last chat was set to. Nothing is
 * hard-coded and nothing new is stored, so a fresh workspace simply falls back
 * to the configured order.
 *
 * Pure functions, so the rules are tested directly (runDefaults.test.ts).
 */
import type { HypervisorThread } from '../../api/hypervisor';
import type { Project } from '../../api/projects';

/** When a chat was last touched, unix seconds (0 when unknown). */
export function lastActivity(t: Pick<HypervisorThread, 'updated_at' | 'created_at'>): number {
  return t.updated_at ?? t.created_at ?? 0;
}

/** Newest first by last activity; ties keep list order. */
function byRecency<T extends Pick<HypervisorThread, 'updated_at' | 'created_at'>>(threads: T[]): T[] {
  return threads
    .map((t, i) => ({ t, i }))
    .sort((a, b) => lastActivity(b.t) - lastActivity(a.t) || a.i - b.i)
    .map((x) => x.t);
}

/**
 * The models to offer as one-tap chips: the `count` the user ran most recently
 * with this assistant, newest first, topped up from the assistant's own list
 * (default first) when there is not enough history. Only models the assistant
 * still offers are returned. `current` is always included — replacing the last
 * chip if need be — so the chip row never hides what the chat is set to.
 */
export function recentModels(
  threads: Pick<HypervisorThread, 'assistant' | 'model' | 'updated_at' | 'created_at'>[],
  assistant: string,
  offered: string[],
  current: string,
  count = 3,
): string[] {
  const out: string[] = [];
  const add = (m: string | undefined | null) => {
    if (m && offered.includes(m) && !out.includes(m) && out.length < count) out.push(m);
  };
  for (const t of byRecency(threads)) {
    if ((t.assistant || '') !== assistant) continue;
    add(t.model);
  }
  for (const m of offered) add(m);
  if (current && offered.includes(current) && !out.includes(current)) {
    if (out.length >= count) out[out.length - 1] = current;
    else out.push(current);
  }
  return out;
}

export interface RecentProject {
  project: Project;
  /** Last activity in any chat filed into it (unix seconds), null if none. */
  lastAt: number | null;
}

/**
 * The projects to offer as large tap rows: the `count` with the most recent
 * chat activity, newest first, topped up from the registry's own order when
 * there is not enough history. Archived/deleted ids are skipped. `current` is
 * always present (first, if it was not already among them), so the ticked row
 * is never behind "More…".
 */
export function recentProjects(
  threads: Pick<HypervisorThread, 'project_id' | 'updated_at' | 'created_at'>[],
  projects: Project[],
  current: string,
  count = 4,
): RecentProject[] {
  const last = new Map<string, number>();
  for (const t of threads) {
    const id = t.project_id || '';
    if (!id) continue;
    last.set(id, Math.max(last.get(id) ?? 0, lastActivity(t)));
  }
  const known = new Map(projects.map((p) => [p.id, p]));
  const ranked = [...last.entries()]
    .filter(([id]) => known.has(id))
    .sort((a, b) => b[1] - a[1])
    .map(([id, at]) => ({ project: known.get(id)!, lastAt: at as number | null }));
  for (const p of projects) {
    if (ranked.length >= count) break;
    if (!last.has(p.id)) ranked.push({ project: p, lastAt: null });
  }
  const out = ranked.slice(0, count);
  if (current && known.has(current) && !out.some((r) => r.project.id === current)) {
    const row = ranked.find((r) => r.project.id === current) ?? {
      project: known.get(current)!,
      lastAt: last.get(current) ?? null,
    };
    out.unshift(row);
    if (out.length > count) out.pop();
  }
  return out;
}

/** The chat the user started most recently (by creation time), or null. */
export function lastStartedChat<T extends Pick<HypervisorThread, 'created_at'>>(threads: T[]): T | null {
  let best: T | null = null;
  for (const t of threads) {
    if (t.created_at == null) continue;
    if (!best || (t.created_at ?? 0) > (best.created_at ?? 0)) best = t;
  }
  return best;
}

/**
 * What a NEW chat should start with: the project and model of the last chat the
 * user started ("same as last chat"). A project's saved defaults still win: the
 * caller seeds from the project record, and `model` here is only meant to be
 * applied when that project has no saved model of its own (see
 * `projectSetsModel`). Returns nulls for anything that cannot be honoured —
 * an archived project, a model this assistant no longer offers, or a last chat
 * on a different agent.
 */
export function newChatPrefill(
  last: Pick<HypervisorThread, 'project_id' | 'model' | 'assistant'> | null,
  projects: Project[],
  assistant: string,
  offered: string[],
): { project: string | null; model: string | null } {
  if (!last) return { project: null, model: null };
  const pid = last.project_id || '';
  const project = pid && projects.some((p) => p.id === pid) ? pid : pid ? null : '';
  const model =
    (last.assistant || '') === assistant && last.model && offered.includes(last.model)
      ? last.model
      : null;
  return { project, model };
}

/** True when a project record stores its own model (so it beats "same as last chat"). */
export function projectSetsModel(p: Pick<Project, 'default_model'> | null): boolean {
  return !!p?.default_model;
}

/** The folder a project's chats should start in, or '' when it has none. */
export function projectFolder(p: Pick<Project, 'workdirs'> | null): string {
  return p?.workdirs?.find((w) => !!w) ?? '';
}

/** Compact age for a row hint: "now", "12m", "3h", "2d", "5w". */
export function ago(atSec: number | null, nowSec: number): string {
  if (atSec == null || !(atSec > 0)) return '';
  const s = Math.max(0, nowSec - atSec);
  if (s < 60) return 'now';
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  if (s < 86400 * 7) return `${Math.floor(s / 86400)}d`;
  return `${Math.floor(s / (86400 * 7))}w`;
}
