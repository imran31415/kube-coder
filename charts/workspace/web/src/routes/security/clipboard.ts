import { pushToast } from '../../store/ui';

/**
 * Copy text and say so: "Path copied", "Script copied".
 *
 * The clipboard is refused outside a secure page or without permission. The
 * text is on screen either way, so a refusal says how to get it by hand.
 */
export async function copyText(text: string, what: string): Promise<void> {
  try {
    if (!navigator.clipboard) throw new Error('no clipboard');
    await navigator.clipboard.writeText(text);
    pushToast(`${what} copied`, { kind: 'success' });
  } catch {
    pushToast(`Could not copy. Select the ${what.toLowerCase()} and copy it by hand.`, {
      kind: 'warn',
    });
  }
}
