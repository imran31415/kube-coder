import { useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import type { EvidenceParts } from '../../api/scans';
import { copyText } from './clipboard';
import { ScannerText } from './ScannerText';

type Tab = 'what' | 'reproduce';

const TABS: { key: Tab; label: string }[] = [
  { key: 'what', label: 'What happened' },
  { key: 'reproduce', label: 'Reproduce' },
];

/**
 * The proof for one finding: what the scanner saw, and how to see it again.
 *
 * Two tabs rather than one long column, because they answer two different
 * questions: "is this real?" and "how do I check my fix?". A tab with
 * nothing in it is not offered, and the script comes with a Copy button
 * because pasting it into a terminal is the whole point of it.
 */
export function EvidenceTabs({
  evidenceId,
  parts,
  inDownload,
}: {
  /** "EV-0001". Absent from an older server, and then simply not shown. */
  evidenceId?: string;
  parts: EvidenceParts;
  /** Whether this scan's download exists yet, so the box can say the
   *  evidence is in it. */
  inDownload: boolean;
}) {
  const [picked, setPicked] = useState<Tab>('what');
  const filled: Record<Tab, boolean> = {
    what: Boolean(parts.what),
    reproduce: Boolean(parts.steps || parts.script),
  };
  const tabs = TABS.filter((t) => filled[t.key]);
  const tab = filled[picked] ? picked : tabs[0]?.key;

  return (
    <section class="evidence" aria-label="Evidence">
      <header class="evidence-head">
        <h4>Evidence {evidenceId ? <span class="mono">{evidenceId}</span> : null}</h4>
        {inDownload ? <small>Included in the scan download</small> : null}
      </header>
      {tabs.length > 1 ? (
        <div class="evidence-tabs" role="tablist">
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={t.key === tab}
              onClick={() => setPicked(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>
      ) : null}
      <div class="evidence-body" role={tabs.length > 1 ? 'tabpanel' : undefined}>
        {tab === 'what' ? <ScannerText text={parts.what} /> : null}
        {tab === 'reproduce' ? (
          <>
            {parts.steps ? <ScannerText text={parts.steps} /> : null}
            {parts.script ? (
              <div class="evidence-script">
                <Button
                  size="sm"
                  variant="secondary"
                  aria-label="Copy script"
                  onClick={() => void copyText(parts.script, 'Script')}
                >
                  <Icon name="copy" size={12} />
                  Copy
                </Button>
                <pre tabIndex={0}>
                  <code>{parts.script}</code>
                </pre>
              </div>
            ) : null}
          </>
        ) : null}
        {tab ? null : <p class="muted">The scanner recorded no evidence for this finding.</p>}
      </div>
    </section>
  );
}
