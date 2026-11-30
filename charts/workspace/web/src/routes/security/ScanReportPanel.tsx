import { useMemo, useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { MutatorOnly } from '../../components/MutatorOnly';
import { pushToast } from '../../store/ui';
import type { ScanReport } from '../../api/scans';
// The one Markdown path in this SPA: it sanitises what it renders, which is
// required here — a report's text is written by a language model.
import { renderMarkdown } from '../hypervisor/transcript';
import { openReportInChat, type ReportChatTarget } from './reportChat';

/**
 * The scanner's write-up, in a panel beside the scan: about a quarter of a
 * wide screen, stacked under the scan on a narrow one.
 *
 * It opens with where the file is saved. The report is a file on the user's
 * workspace that outlives this page, and that path is how they get back to
 * it — so it is said first, not left as a footnote under several screens of
 * text. The same path is what "Open in new chat" hands to the agent.
 */
export function ScanReportPanel({
  report,
  target,
  onClose,
}: {
  report: ScanReport;
  /** The scanned app, so the chat can name it. */
  target: ReportChatTarget;
  onClose: () => void;
}) {
  // A report runs to 256 KB, and the page re-renders on every scan update;
  // parsing and sanitising it again each time would make scrolling stutter.
  const html = useMemo(() => renderMarkdown(report.text), [report.text]);
  return (
    <aside class="scan-report" aria-label="Scanner report">
      <header class="scan-report-head">
        <h3>Scanner report</h3>
        <Button variant="ghost" size="sm" iconOnly onClick={onClose} aria-label="Hide report">
          <Icon name="close" />
        </Button>
      </header>
      {report.location ? (
        <div class="scan-report-saved">
          <Icon name="check" size={14} />
          <div class="scan-report-saved-body">
            <p>Saved in your workspace at</p>
            <code>{report.location}</code>
            <ReportActions target={target} location={report.location} />
          </div>
        </div>
      ) : null}
      <div
        class="scan-report-body"
        tabIndex={0}
        role="region"
        aria-label="Report text"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    </aside>
  );
}

/**
 * The report's two actions — talk it through in a chat (#924), or take the
 * path — and, after a failed start, why it failed.
 *
 * The reason is said in place rather than in a toast: the toast is gone in a
 * few seconds, and the reason ("Claude needs an API key…") is something the
 * user has to act on. The accessible name stays "Open in new chat" while the
 * label changes, as on the Board's "Open in chat": a control that renames
 * itself mid-click is one a screen reader loses track of.
 *
 * Disabled while the chat is being created, so a double click makes one chat:
 * Preact re-renders in a microtask, which runs before the second click.
 */
function ReportActions({ target, location }: { target: ReportChatTarget; location: string }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function open() {
    setOpening(true);
    setError(null);
    try {
      await openReportInChat(target, location);
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : 'Something went wrong.');
    } finally {
      setOpening(false);
    }
  }

  return (
    <>
      <div class="scan-report-actions">
        <MutatorOnly>
          <Button
            variant="primary"
            size="sm"
            disabled={opening}
            aria-busy={opening}
            aria-label="Open in new chat"
            title="Start a chat that reads this report with you"
            onClick={() => void open()}
          >
            <Icon name="chat" size={12} />
            {opening ? 'Opening chat…' : error ? 'Try again' : 'Open in new chat'}
          </Button>
        </MutatorOnly>
        <Button variant="secondary" size="sm" onClick={() => void copyPath(location)}>
          <Icon name="copy" size={12} />
          Copy path
        </Button>
      </div>
      {error ? (
        <p class="scan-report-error" role="alert">
          Couldn’t start the chat: {error}
        </p>
      ) : null}
    </>
  );
}

/** The clipboard is refused outside a secure page or without permission; the
 *  path is on screen either way, so a refusal says how to get it by hand. */
async function copyPath(path: string): Promise<void> {
  try {
    if (!navigator.clipboard) throw new Error('no clipboard');
    await navigator.clipboard.writeText(path);
    pushToast('Path copied', { kind: 'success' });
  } catch {
    pushToast('Could not copy. Select the path and copy it by hand.', { kind: 'warn' });
  }
}
