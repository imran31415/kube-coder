import { SEVERITIES, severityLabel, type ScanCounts } from '../../api/scans';

/**
 * How many findings at each severity, as a bar and four numbers, and what
 * the scanner did not get to.
 *
 * The coverage note sits under the numbers on purpose: it is what stops them
 * reading as the full account of the app.
 */
export function SeverityCounts({ counts, caveats }: { counts: ScanCounts; caveats: string[] }) {
  const levels = [
    ...SEVERITIES.map((s) => ({ key: s as string, label: severityLabel(s), count: counts[s] })),
    // Severities we do not recognise are counted, never dropped.
    { key: 'none', label: severityLabel(''), count: counts.other },
  ];
  return (
    <section class="scan-counts" aria-label="Findings by severity">
      <div class="scan-counts-bar" aria-hidden="true">
        {levels
          .filter((l) => l.count > 0)
          .map((l) => (
            <i key={l.key} class={`sev-${l.key}`} style={{ flexGrow: l.count }} />
          ))}
      </div>
      <ul class="scan-counts-grid">
        {levels
          .filter((l) => l.key !== 'none' || l.count > 0)
          .map((l) => (
            <li key={l.key} class={l.count ? `sev-${l.key}` : 'is-zero'}>
              <b>{l.count}</b>
              <span>{l.label}</span>
            </li>
          ))}
      </ul>
      {caveats.length ? (
        <div class="scan-counts-cover">
          <strong>Not fully covered</strong>
          <ul>
            {caveats.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
