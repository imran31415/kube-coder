import { useState } from 'preact/hooks';
import { continueTask } from '../../store/tasks';
import { navigate } from '../../store/router';

const FALLBACK_ERROR = "Couldn't start the new build. Try again.";

/**
 * One Continue click (#957), shared by the Build page, the Mission Control
 * card and its drawer, so all three behave the same:
 *
 *   - while the server starts the new Build, `isBusy(id)` is true and a
 *     second click is ignored;
 *   - on success, or when it was already continued, it opens that Build;
 *   - on failure, `errorFor(id)` holds the server's one short sentence, and
 *     `onError` (if given) receives it too, e.g. to toast where there is no
 *     room for an inline line.
 *
 * State is keyed by task id, so an error on one Build never shows on the
 * next Build the same page opens.
 */
export function useContinue(onError?: (message: string) => void) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; message: string } | null>(null);

  async function run(taskId: string): Promise<void> {
    if (busyId) return;
    setBusyId(taskId);
    setFailed(null);
    const result = await continueTask(taskId);
    setBusyId(null);
    const target = result.newId ?? result.existingId;
    if (target) {
      navigate(`/tasks/${encodeURIComponent(target)}`);
      return;
    }
    const message = result.error ?? FALLBACK_ERROR;
    setFailed({ id: taskId, message });
    onError?.(message);
  }

  return {
    run,
    isBusy: (taskId: string) => busyId === taskId,
    errorFor: (taskId: string) => (failed?.id === taskId ? failed.message : null),
  };
}
