import { severityLabel, type Severity } from '../../api/scans';

/**
 * A severity, as a coloured mark and its name.
 *
 * Each of the four has its own colour, so critical does not look like high.
 * The name is always beside it: colour alone is lost on a printout and to
 * anyone who cannot tell the colours apart.
 */
export function SeverityTag({ severity }: { severity: Severity | '' }) {
  return <span class={`sev sev-${severity || 'none'}`}>{severityLabel(severity)}</span>;
}
