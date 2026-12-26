/**
 * Put `text` on the clipboard, or throw.
 *
 * `navigator.clipboard` only exists on a secure page (https or localhost), and
 * even there it can be refused (permissions policy, an embedding iframe). A
 * workspace reached over plain http — a port-forward, a LAN address — has no
 * Clipboard API at all, so fall back to the legacy select-and-`execCommand`
 * copy, which still works there while the click's user activation lasts.
 * Throws when neither path copied, so callers never report a copy that didn't
 * happen.
 */
export async function writeClipboard(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      /* refused — try the legacy path below */
    }
  }
  if (!legacyCopy(text)) throw new Error('clipboard unavailable');
}

function legacyCopy(text: string): boolean {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  // Off-screen but still selectable (display:none / visibility:hidden can't be).
  ta.style.position = 'fixed';
  ta.style.top = '0';
  ta.style.left = '-9999px';
  ta.style.opacity = '0';
  const prevFocus = document.activeElement as HTMLElement | null;
  document.body.appendChild(ta);
  try {
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    return typeof document.execCommand === 'function' && document.execCommand('copy');
  } catch {
    return false;
  } finally {
    ta.remove();
    prevFocus?.focus?.();
  }
}
