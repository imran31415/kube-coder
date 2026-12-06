import { Icon } from '../Icon';
import './composer.css';

const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.userAgent || '');
/** Human label for the toggle shortcut, matching the platform's modifier. */
export const EXPAND_SHORTCUT = IS_MAC ? '⌘⇧E' : 'Ctrl+Shift+E';

/**
 * Maximize/minimize toggle for a chat composer (see useComposerSize). Sits in
 * the composer's top-right corner in its own gutter beside the textarea, so it
 * never covers the textarea's scrollbar. Mouse-down is swallowed so clicking it
 * keeps focus — and the caret — in the textarea.
 */
export function ComposerExpandButton({
  expanded,
  onToggle,
  controls,
}: {
  expanded: boolean;
  onToggle: () => void;
  /** id of the textarea it resizes. */
  controls?: string;
}) {
  const label = expanded ? 'Collapse composer' : 'Expand composer';
  return (
    <button
      type="button"
      class="composer-expand-btn"
      aria-expanded={expanded}
      aria-controls={controls}
      aria-label={label}
      title={`${label} (${EXPAND_SHORTCUT})`}
      onMouseDown={(e) => e.preventDefault()}
      onClick={onToggle}
    >
      <Icon name={expanded ? 'collapse' : 'expand'} size={14} />
    </button>
  );
}
