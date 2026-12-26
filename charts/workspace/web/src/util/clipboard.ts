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
  // On an insecure page writeText can only be refused, and waiting for that
  // refusal can outlive the click's user activation (WebKit allows about a
  // second), so copy synchronously, inside the click, before yielding.
  if (window.isSecureContext === false || !navigator.clipboard?.writeText) {
    if (!legacyCopy(text)) throw new Error('clipboard unavailable');
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    /* refused (permissions policy, an embedding iframe) — try the legacy path */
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
  // 16px or larger, or iOS Safari zooms the page when the field takes focus.
  ta.style.fontSize = '16px';
  const prevFocus = document.activeElement as HTMLElement | null;
  // Selecting the textarea takes over the page's selection: keep the user's.
  const sel = document.getSelection();
  const prevRanges = sel ? Array.from({ length: sel.rangeCount }, (_, i) => sel.getRangeAt(i)) : [];
  document.body.appendChild(ta);
  try {
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, text.length);
    return typeof document.execCommand === 'function' && document.execCommand('copy');
  } catch {
    return false;
  } finally {
    ta.remove();
    prevFocus?.focus?.({ preventScroll: true });
    if (sel && prevRanges.length) {
      sel.removeAllRanges();
      for (const r of prevRanges) sel.addRange(r);
    }
  }
}
