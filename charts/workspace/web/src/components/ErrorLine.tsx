import './ErrorLine.css';

/**
 * One short sentence that says what went wrong, and one button that does
 * something about it. The full reason belongs in the console, not here.
 */
export function ErrorLine({
  message,
  actionLabel = 'Try again',
  onAction,
}: {
  message: string;
  actionLabel?: string;
  onAction?: () => void;
}) {
  return (
    <p class="error-line" role="alert">
      <span>{message}</span>
      {onAction && (
        <button type="button" class="btn btn-secondary btn-sm" onClick={onAction}>
          {actionLabel}
        </button>
      )}
    </p>
  );
}
