import { useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { downloadScan, type ScanDetail } from '../../api/scans';
import { ApiError, isErrorResponse } from '../../api/client';
import { openReportInChat, reportLocation } from './reportChat';

type Action = 'chat' | 'download';

const FAILED: Record<Action, string> = {
  chat: 'Could not start the chat.',
  download: 'Could not download. Check your connection and try again.',
};

/** The one line a person reads when an action fails. The server's refusals
 *  are already written to be shown; anything else gets our own short line,
 *  never a stack trace or a browser's "Failed to fetch". */
function reason(action: Action, err: unknown): string {
  if (action === 'chat') {
    return err instanceof Error && err.message ? `${FAILED.chat} ${err.message}` : FAILED.chat;
  }
  return err instanceof ApiError && isErrorResponse(err.body) ? err.message : FAILED.download;
}

/**
 * What to do with a finished scan: talk it through in a chat (#924), or take
 * it away as one file.
 *
 * A failure is said in one line under the buttons, and the button that
 * failed becomes "Try again". Not a toast: a toast is gone in a few seconds,
 * and the reason is something the user has to act on. Each accessible name
 * stays the same while its label changes, because a control that renames
 * itself mid-click is one a screen reader loses track of.
 *
 * A button is disabled while its request is out, so a double click starts
 * one chat and one download.
 */
export function ScanActions({ scan }: { scan: ScanDetail }) {
  const [busy, setBusy] = useState<Action | null>(null);
  const [failed, setFailed] = useState<{ action: Action; text: string } | null>(null);
  const location = reportLocation(scan);
  const download = scan.download;

  async function run(action: Action, work: () => Promise<void>) {
    setBusy(action);
    setFailed(null);
    try {
      await work();
    } catch (err) {
      setFailed({ action, text: reason(action, err) });
    } finally {
      setBusy(null);
    }
  }

  if (!location && !download) return null;
  return (
    <div class="scan-actions">
      <div class="scan-actions-row">
        {location ? (
          <Button
            disabled={busy === 'chat'}
            aria-busy={busy === 'chat'}
            aria-label="Open in new chat"
            title="Start a chat that reads this report with you"
            onClick={() => void run('chat', () => openReportInChat(scan.target, location))}
          >
            <Icon name="chat" size={14} />
            {busy === 'chat' ? 'Opening chat…' : failed?.action === 'chat' ? 'Try again' : 'Open in new chat'}
          </Button>
        ) : null}
        {download ? (
          <Button
            variant="primary"
            disabled={busy === 'download'}
            aria-busy={busy === 'download'}
            aria-label="Download report and evidence"
            title="One zip: the report, and the evidence for every finding"
            onClick={() => void run('download', () => downloadScan(scan.id, download.name))}
          >
            <Icon name="download" size={14} />
            {busy === 'download'
              ? 'Preparing…'
              : failed?.action === 'download'
                ? 'Try again'
                : 'Download report and evidence'}
          </Button>
        ) : null}
      </div>
      {failed ? (
        <p class="scan-actions-error" role="alert">
          {failed.text}
        </p>
      ) : null}
    </div>
  );
}
