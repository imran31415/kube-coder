import { sendBackStagedActions } from '../../api/boards';
import { startFixBuild, type FixTarget } from '../../api/pulls';
import { sendMessage } from '../../api/tasks';
import { newApprovalId } from '../../store/boards';

/** What to say once the message is on its way, and where to follow it. */
export interface FixSent {
  text: string;
  link: string;
  path: string;
}

/** Where the message goes, in the words the dialog uses. */
export const FIX_TARGET_NAME: Record<FixTarget['kind'], string> = {
  factory: 'the Factory agent that opened it',
  build: 'the Build that is working on it',
  new_build: 'a new Build on the same branch',
};

/**
 * Hand the message to its target through the route that target already has:
 * a Factory send-back or a message to a Build, so their own checks and
 * errors apply. A new Build is started by the pull request's own route,
 * which takes everything but the message from the Build that opened it.
 */
export async function sendFix(
  repo: string,
  number: number,
  target: FixTarget,
  message: string,
): Promise<FixSent> {
  if (target.kind === 'factory') {
    await sendBackStagedActions(target.board_id, target.item_id, {
      approval_id: newApprovalId(),
      note: message,
    });
    return {
      text: 'Sent back to the Factory agent.',
      link: 'Open the card',
      path: `/board?board=${encodeURIComponent(target.board_id)}&review=${encodeURIComponent(target.item_id)}`,
    };
  }
  if (target.kind === 'build') {
    await sendMessage(target.task_id, message);
    return {
      text: 'Sent to the Build.',
      link: 'Open the Build',
      path: `/tasks/${encodeURIComponent(target.task_id)}`,
    };
  }
  const task = await startFixBuild(repo, number, message);
  return {
    text: 'A new Build is fixing it. Publish from that Build when it is done.',
    link: 'Open the Build',
    path: `/tasks/${encodeURIComponent(task.task_id)}`,
  };
}
