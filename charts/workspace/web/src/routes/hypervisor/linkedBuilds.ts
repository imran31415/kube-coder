import { signal } from '@preact/signals';
import type { LinkedBuild, LinkedItem } from '../../api/hypervisor';

/**
 * The open chat's Linked work Builds, by task id (#1159), so a Build chip in
 * the transcript shows the same title and status as its Linked work row
 * without a request of its own.
 *
 * `LinkedWork` is the only writer: it publishes here in the same step that it
 * sets its own state, which happens only when its poll's answer changed. A
 * chip that reads the signal therefore re-renders only on a real change, and
 * an idle chat queues no updates (#833).
 */
export interface LinkedBuildIndex {
  /** The chat this index belongs to; '' when no chat has loaded one. */
  threadId: string;
  byTask: ReadonlyMap<string, LinkedBuild>;
}

const EMPTY: LinkedBuildIndex = { threadId: '', byTask: new Map() };

export const linkedBuilds = signal<LinkedBuildIndex>(EMPTY);

/** Index a `/linked` answer's Builds under their task ids. */
export function indexBuilds(threadId: string, items: LinkedItem[]): LinkedBuildIndex {
  const byTask = new Map<string, LinkedBuild>();
  for (const it of items) if (it.kind === 'build' && it.task_id) byTask.set(it.task_id, it);
  return { threadId, byTask };
}

/** Publish a chat's changed Linked work answer. */
export function publishLinkedBuilds(threadId: string, items: LinkedItem[]): void {
  linkedBuilds.value = indexBuilds(threadId, items);
}

/** Start a chat's index empty unless it already holds that chat's Builds
 *  (a remount of the same chat keeps them, and writes nothing). */
export function resetLinkedBuildsFor(threadId: string): void {
  if (linkedBuilds.value.threadId !== threadId) linkedBuilds.value = { threadId, byTask: new Map() };
}

/** The Linked work row behind a chip, or undefined when the open chat's list
 *  does not have it (deleted, started by another chat, or not loaded yet). */
export function linkedBuildFor(index: LinkedBuildIndex, taskId: string): LinkedBuild | undefined {
  return index.byTask.get(taskId);
}
