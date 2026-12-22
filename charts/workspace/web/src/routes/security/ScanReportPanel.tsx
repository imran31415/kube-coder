import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import type { ScanReport } from '../../api/scans';
import { copyText } from './clipboard';
import { ScannerText } from './ScannerText';

/**
 * The scanner's own write-up, in a panel beside the scan: about a quarter of
 * a wide screen, stacked under the scan on a narrow one.
 *
 * Called "Scanner notes" and closed until asked for. The page itself is the
 * report now, built from the findings, and this free text was written by the
 * scanner's model: worth reading, not the result. It still opens with where
 * its file is saved, because that file outlives this page.
 */
export function ScanReportPanel({ report, onClose }: { report: ScanReport; onClose: () => void }) {
  return (
    <aside class="scan-report" aria-label="Scanner notes">
      <header class="scan-report-head">
        <h3>Scanner notes</h3>
        <Button variant="ghost" size="sm" iconOnly onClick={onClose} aria-label="Hide scanner notes">
          <Icon name="close" />
        </Button>
      </header>
      {report.location ? (
        <div class="scan-report-saved">
          <p>Saved in your workspace at</p>
          <code>{report.location}</code>
          <Button variant="secondary" size="sm" onClick={() => void copyText(report.location, 'Path')}>
            <Icon name="copy" size={12} />
            Copy path
          </Button>
        </div>
      ) : null}
      <div class="scan-report-body" tabIndex={0} role="region" aria-label="Scanner notes text">
        <ScannerText text={report.text} markdownOnly />
      </div>
    </aside>
  );
}
