import { Button } from '../../components/primitives/Button';
import { MutatorOnly } from '../../components/MutatorOnly';
import {
  HEAD_FACTS,
  MORE_FACTS,
  MORE_SECTIONS,
  evidenceParts,
  extraFields,
  fieldText,
  findingWhere,
  severityOf,
  type Finding,
} from '../../api/scans';
import { dismissFinding } from '../../store/scans';
import { EvidenceTabs } from './EvidenceTabs';
import { ScannerText } from './ScannerText';
import { SeverityTag } from './SeverityTag';

interface Row {
  key: string;
  label: string;
  value: string;
}

function filled(rows: { key: string; label: string }[], finding: Finding): Row[] {
  return rows
    .map((row) => ({ ...row, value: fieldText(finding[row.key]) }))
    .filter((row) => row.value);
}

/**
 * One finding, in the scanner's own words (#726).
 *
 * Nothing here rewrites, summarises or re-scores what the scanner reported:
 * this is a security claim about the user's app, and paraphrasing it would
 * put words the tool never said next to its name.
 *
 * It leads with the three things a person needs to act: why it matters, the
 * proof, and the fix. Everything else the scanner said is one click away
 * under "More detail", including fields this page has no name for, so a
 * newer scanner version never has evidence silently dropped.
 */
export function FindingDetail({
  scanId,
  finding,
  dismissed,
  evidenceId,
  inDownload,
}: {
  scanId: string;
  finding: Finding;
  dismissed: boolean;
  evidenceId?: string;
  inDownload: boolean;
}) {
  const where = findingWhere(finding);
  const impact = fieldText(finding.impact);
  const fix = fieldText(finding.remediation_steps);
  const facts = filled(HEAD_FACTS, finding);
  const moreFacts = filled(MORE_FACTS, finding);
  const moreSections = filled(MORE_SECTIONS, finding);
  const extras = extraFields(finding);

  return (
    <article class="finding-detail" aria-label="Finding">
      <header>
        <div class="finding-detail-tags">
          <SeverityTag severity={severityOf(finding)} />
          {dismissed ? <span class="finding-dismissed">Dismissed</span> : null}
        </div>
        <h3>{fieldText(finding.title) || finding.id}</h3>
        {where || facts.length ? (
          <p class="finding-facts">
            {where ? (
              <span>
                Endpoint <b>{where}</b>
              </span>
            ) : null}
            {facts.map((f) => (
              <span key={f.key}>
                {/* "CWE-89" already says CWE. */}
                {f.value.toUpperCase().startsWith(f.label) ? null : `${f.label} `}
                <b>{f.value}</b>
              </span>
            ))}
          </p>
        ) : null}
      </header>

      {impact ? (
        <section>
          <h4>Why it matters</h4>
          <ScannerText text={impact} />
        </section>
      ) : null}

      <EvidenceTabs evidenceId={evidenceId} parts={evidenceParts(finding)} inDownload={inDownload} />

      {fix ? (
        <section>
          <h4>How to fix it</h4>
          <ScannerText text={fix} />
        </section>
      ) : null}

      {moreFacts.length || moreSections.length || extras.length ? (
        <details class="finding-more">
          <summary>More detail</summary>
          {moreFacts.length ? (
            <p class="finding-facts">
              {moreFacts.map((f) => (
                <span key={f.key}>
                  {f.label} <b>{f.value}</b>
                </span>
              ))}
            </p>
          ) : null}
          {moreSections.map((s) => (
            <section key={s.key}>
              <h4>{s.label}</h4>
              <ScannerText text={s.value} />
            </section>
          ))}
          {extras.map((e) => (
            <section key={e.key}>
              <h4 class="mono">{e.key}</h4>
              <pre>
                <code>{e.value}</code>
              </pre>
            </section>
          ))}
        </details>
      ) : null}

      <MutatorOnly>
        <footer>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void dismissFinding(scanId, finding.id, dismissed ? 'open' : 'dismissed')}
          >
            {dismissed ? 'Restore' : 'Dismiss'}
          </Button>
          <small>
            {dismissed
              ? 'Dismissed findings stay in the list and in the download.'
              : 'Not a real problem for your app? Dismiss it. It stays in the list.'}
          </small>
        </footer>
      </MutatorOnly>
    </article>
  );
}
