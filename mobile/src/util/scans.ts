/**
 * Pure scan helpers (#726) — kept React-Native-free so the node-side vitest
 * suite can exercise them, mirroring `util/feed.ts`.
 *
 * These carry the one presentational rule that actually matters: an empty
 * findings list is produced by a clean scan AND by every way a scan can fail
 * to reach the app, so nothing here ever renders a bare count.
 */
import type { Finding, ScanSummary, ScanMode, ScanUsage, Severity } from '../api/types';
import { SCAN_SEVERITIES } from '../api/types';

/** How long each depth takes. Shown beside the choice, because the scanner's
 *  own default is its deepest mode and the time cost IS part of the choice. */
export const MODE_LABELS: Record<ScanMode, string> = {
  quick: 'Quick · ~5 min',
  standard: 'Standard · ~45 min',
  deep: 'Deep · 1–4 hrs',
};

/** The status in words, as the dashboard shows it — never the raw code. */
export const STATUS_LABELS: Record<string, string> = {
  running: 'Scanning',
  done: 'Finished',
  stopped: 'Stopped',
  failed: 'Failed',
  interrupted: 'Cut short',
};

/** A scan still doing work — what drives polling and the Stop button. */
export function isLiveScan(scan: { status: string }): boolean {
  return scan.status === 'running';
}

/**
 * What the scan is OF: the app's name. Never its port (#1008), and never the
 * address the scanner reached it on — an internal container address the user
 * cannot open.
 */
export function scanTitle(scan: { target: { name: string; port: number } }): string {
  return scan.target.name || 'Your app';
}

/** What to call an app on the start form: the server's label, else its
 *  name, else plainly "Your app" — never "Port 3000" (#1008). */
export function targetLabel(target: { label?: string; name: string }): string {
  return target.label || target.name || 'Your app';
}

/** Sort key: worst first, unknown severity last but never hidden. */
export function severityRank(finding: Finding): number {
  const sev = severityOf(finding);
  return sev ? SCAN_SEVERITIES.indexOf(sev) : SCAN_SEVERITIES.length;
}

export function sortFindings(findings: Finding[]): Finding[] {
  return [...findings].sort(
    (a, b) => severityRank(a) - severityRank(b) || a.id.localeCompare(b.id),
  );
}

/**
 * What a scan's outcome says in a list row.
 *
 * Never a bare number. "0 findings" over a scan whose credentials were
 * rejected, or that never reached the app, reads as an all-clear — which is
 * the most dangerous thing a security surface can say.
 */
export function outcomeLabel(scan: ScanSummary): string {
  if (scan.status === 'running') return 'Scanning…';
  if (scan.end_reason === 'user_stopped') return 'Stopped by you — partly checked';
  if (scan.end_reason === 'budget_reached') return 'Hit its spending limit — partly checked';
  if (scan.status === 'failed') return 'Could not run — nothing was checked';
  if (scan.status === 'interrupted') return 'Interrupted — partly checked';
  if (scan.status === 'stopped') return 'Stopped early — partly checked';
  const n = scan.counts?.total ?? 0;
  if (n) return `${n} to look at`;
  // Only an all-clear when the scanner says it got through the app: it can
  // finish, write its report, and separately record that it ran out of room.
  return scan.coverage?.complete === false
    ? 'Finished — but not all checked'
    : 'Finished — nothing found';
}

/**
 * What an empty problems list says. Mirrors the dashboard's helper of the
 * same name: a problem is listed only once the scanner has proven it, so a
 * scan that ended early usually lists none, and "no problems were recorded"
 * there reads as an all-clear for a scan that never got that far.
 */
export function emptyFindingsText(scan: {
  status: string;
  coverage?: { complete: boolean };
  report?: unknown;
  usage?: { requests?: number };
}): string {
  if (scan.status === 'running') {
    return 'Nothing found yet. A problem shows up here the moment the scanner proves it is real.';
  }
  // A scan that never reached the app: "none confirmed before the scan
  // ended" under "could not run, so nothing was checked" contradicts it.
  if (scan.status === 'failed' && !scan.usage?.requests) {
    return 'Nothing was checked, so there is nothing to list.';
  }
  if (scan.status === 'done' && scan.coverage?.complete !== false) {
    return 'No problems were recorded for this scan.';
  }
  // Only when there is a report: a scan that failed at start never writes one.
  return (
    'None confirmed before the scan ended. A problem is listed only once the ' +
    'scanner has proven it, so a scan that ends early often shows none.' +
    (scan.report ? ' The scanner’s notes are below.' : '')
  );
}

/** Money spent, against the cap when there is one. */
export function spendLabel(scan: {
  usage?: ScanUsage;
  budget_usd: number | null;
}): string {
  const spent = scan.usage?.cost_usd ?? 0;
  const text = `$${spent.toFixed(4)}`;
  return scan.budget_usd ? `${text} of $${scan.budget_usd.toFixed(2)}` : text;
}

/** Short relative age for a unix-seconds timestamp. */
export function scanAgeLabel(ts: number, now: number = Date.now()): string {
  const secs = Math.max(0, Math.floor(now / 1000 - ts));
  if (secs < 60) return 'just now';
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

/**
 * The rest of what the scanner wrote about a finding, in reading order, for
 * the "More detail" fold. The parts a finding leads with (why it matters, the
 * evidence, the fix) each have their own place and are not listed here.
 */
export const MORE_SECTIONS: { key: string; label: string }[] = [
  { key: 'description', label: 'What it is' },
  { key: 'technical_analysis', label: 'Technical detail' },
  { key: 'fix_verification', label: 'How to check the fix' },
];

/** Short facts shown under a finding's title. The endpoint leads them; see
 *  `findingWhere`. */
export const FINDING_FACTS: { key: string; label: string }[] = [
  { key: 'cvss', label: 'CVSS' },
  { key: 'cwe', label: 'CWE' },
  { key: 'cve', label: 'CVE' },
  { key: 'confidence', label: 'Confidence' },
];

/**
 * The four severity colours, each its own so critical never looks like high.
 * The dashboard carries the same values in routes/security/security.css
 * (its dark set, for the default skin); change them together.
 */
export const SEVERITY_COLORS: Record<Severity, string> = {
  critical: '#fb7185',
  high: '#fb923c',
  medium: '#facc15',
  low: '#60a5fa',
};

/** The same four for the Retro skin's light surfaces, all ≥4.5:1 there. */
export const SEVERITY_COLORS_RETRO: Record<Severity, string> = {
  critical: '#9f1239',
  high: '#8f3500',
  medium: '#6e4a00',
  low: '#1b4a9e',
};

/** A finding's severity as one of ours, or '' for anything else. */
export function severityOf(finding: Finding): Severity | '' {
  const sev = (finding.severity || '').toLowerCase() as Severity;
  return SCAN_SEVERITIES.includes(sev) ? sev : '';
}

/** The severity in words. Never colour alone. */
export function severityLabel(severity: Severity | ''): string {
  return severity ? `${severity.charAt(0).toUpperCase()}${severity.slice(1)}` : 'Unrated';
}

/** "POST /rest/user/login": the method joined to the endpoint, once. */
export function findingWhere(finding: Finding): string {
  const endpoint = fieldText(finding.endpoint).trim();
  const method = fieldText(finding.method).trim().toUpperCase();
  if (method && endpoint && !endpoint.toUpperCase().startsWith(method)) {
    return `${method} ${endpoint}`;
  }
  return endpoint || method;
}

/**
 * Findings as the screen lists them: the open ones worst first, then the
 * ones the user dismissed. Dismissed findings are set apart, never hidden.
 */
export function groupFindings(
  findings: Finding[],
  dispositions: Record<string, 'dismissed'>,
): { open: Finding[]; dismissed: Finding[] } {
  const sorted = sortFindings(findings);
  return {
    open: sorted.filter((f) => dispositions[f.id] !== 'dismissed'),
    dismissed: sorted.filter((f) => dispositions[f.id] === 'dismissed'),
  };
}

/** The findings the server says to fix first, in its order. */
export function fixFirstFindings(scan: { findings?: Finding[]; fix_first?: string[] }): Finding[] {
  const byId = new Map((scan.findings ?? []).map((f) => [f.id, f]));
  return (scan.fix_first ?? []).flatMap((id) => byId.get(id) ?? []);
}

const FENCE_RE = /^\s*(`{3,}|~{3,})[\w+#.-]*[ \t]*\r?\n([\s\S]*?)\r?\n?\1\s*$/;

/**
 * A script without the code fence a model wraps it in. Copied as written,
 * the fence becomes part of the script and breaks it when pasted.
 */
export function unfence(text: string): string {
  const match = FENCE_RE.exec(text);
  return match ? match[2] : text.trim();
}

/** The proof for one finding, split the way the evidence box shows it. */
export interface EvidenceParts {
  /** What the scanner saw, in its own words. */
  what: string;
  /** The steps to see it again. */
  steps: string;
  /** The script that does it, ready to paste. */
  script: string;
}

export function evidenceParts(finding: Finding): EvidenceParts {
  return {
    what: fieldText(finding.evidence).trim(),
    steps: fieldText(finding.poc_description).trim(),
    script: unfence(fieldText(finding.poc_script_code)),
  };
}

/** Render any scanner-reported value as text, without losing it. */
export function fieldText(value: unknown): string {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

/**
 * The typed spending limit as the API wants it, or `'invalid'`.
 *
 * `Number(budget)` was used directly at the call site, and anything it cannot
 * parse becomes NaN -- which `JSON.stringify` writes as `null`, which the
 * server reads as "no cap". The field is a `decimal-pad`, which renders a
 * comma separator on de/fr/es, so a user typing `5,50` -- the correct way to
 * write it there -- silently started an *uncapped* deep scan under a label
 * promising a limit. The server's own validator cannot catch it either,
 * because the bad value arrives as `null` rather than as a bad number.
 *
 * A comma is accepted rather than rejected, for that same reason.
 */
export function parseBudget(raw: string): number | null | 'invalid' {
  const text = (raw ?? '').trim();
  if (text === '') return null;
  const value = Number(text.replace(',', '.'));
  return Number.isFinite(value) && value > 0 ? value : 'invalid';
}
