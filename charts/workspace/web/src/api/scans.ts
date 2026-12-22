import { apiGet, apiPost, apiDelete, apiRaw } from './client';
import { saveBlob } from './files';

/**
 * Security scans (#726) — typed client for `/api/scans`.
 *
 * A finding is whatever the scanner wrote. Only the three fields the UI has to
 * reason about are typed; everything else rides in an index signature and is
 * rendered generically, so a scanner version that adds a field shows it
 * without a frontend change, and nothing here can quietly drop evidence.
 */

/** Ours, not the scanner's. `failed` is deliberately not `done`: an empty
 *  findings list from a scan that never ran must never read as a clean pass. */
export type ScanStatus = 'running' | 'done' | 'stopped' | 'failed' | 'interrupted';

export type Severity = 'critical' | 'high' | 'medium' | 'low';

export const SEVERITIES: Severity[] = ['critical', 'high', 'medium', 'low'];

export type ScanMode = 'quick' | 'standard' | 'deep';

/** How long each depth takes. Shown beside the choice, because the time cost
 *  IS part of the choice — the scanner's own default is the deepest one. */
export const MODE_LABELS: Record<ScanMode, string> = {
  quick: 'Quick — about 5 minutes',
  standard: 'Standard — 30 to 60 minutes',
  deep: 'Deep — 1 to 4 hours',
};

export interface Finding {
  id: string;
  severity?: string;
  title?: string;
  /** Everything else the scanner reported, rendered as-is. */
  [k: string]: unknown;
}

/** What is behind a port, as the workspace's probe classifies it (#988). */
export type TargetKind = 'web' | 'http' | 'tcp' | null;

/**
 * An app a scan can point at. The server sends these best first, so the
 * first one is the app a person means (#1008).
 */
export interface ScanTarget {
  /** The app's identity in requests. Never shown: the page talks about
   *  apps, not ports (#1008). */
  port: number;
  name: string;
  /** What the page calls the app — its name, else "Node app", else
   *  "Your app". Absent from an older server; see `targetLabel`. */
  label?: string;
  /** `web` serves a page, `http` is an API. Absent from an older server. */
  kind?: TargetKind;
  /** Bind address as the workspace sees it, e.g. "0.0.0.0" or "127.0.0.1". */
  addr: string;
  /** False only when the scanner has no way to reach the app — it would
   *  connect to nothing and report no problems. */
  reachable: boolean;
  /** Why it is unreachable, in words fit to show. Empty when it is fine. */
  reason: string;
}

export interface ScanUsage {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cost_usd: number;
}

export interface ScanCounts {
  critical: number;
  high: number;
  medium: number;
  low: number;
  /** Severities the scanner reported that we do not recognise. Never dropped. */
  other: number;
  total: number;
}

/** The scanner's own verdict on whether its run covered the whole app.
 *  Absent on an older record, which is "unknown" — never treat it as a yes. */
export interface ScanCoverage {
  complete: boolean;
  /** The scanner's own sentences about what it did not get to. */
  caveats: string[];
}

/** The scanner's write-up, plus where the file sits on the workspace. */
export interface ScanReport {
  text: string;
  /** Path to the saved Markdown file, to show so the user can open it
   *  themselves. Opaque — built by the backend, never parsed here. */
  location: string;
}

/** Why a finished scan ended, as the server classifies it. The page picks its
 *  headline and next step by this, never by the wording of `error`. Empty
 *  while a scan runs. */
export type EndReason =
  | 'completed'
  | 'user_stopped'
  | 'budget_reached'
  | 'provider_error'
  | 'scanner_error'
  | 'process_vanished'
  | 'workspace_restarted'
  | 'lost_track';

export interface ScanSummary {
  id: string;
  status: ScanStatus;
  /** Absent from an older server; `outcomeView` falls back on `status`. */
  end_reason?: EndReason | '';
  backend: string;
  target: { port: number; name: string; url: string };
  mode: ScanMode;
  model: string;
  budget_usd: number | null;
  instruction: string;
  usage: ScanUsage;
  counts: ScanCounts;
  started_at: number;
  ended_at: number | null;
  error: string | null;
  coverage?: ScanCoverage;
}

/** The file a finished scan can be downloaded as. */
export interface ScanDownload {
  /** What the browser saves the zip as, e.g. "juice-shop-scan.zip". */
  name: string;
  /** Where the report inside it also sits on the workspace, for a chat to
   *  read. Opaque, and absent when the file could not be written. */
  report_location?: string;
}

export interface ScanDetail extends ScanSummary {
  /** As the scanner wrote them, with secrets already removed by the server. */
  findings: Finding[];
  /** Our own evidence ID for each finding, e.g. "EV-0001", keyed by finding
   *  id. It never changes once given. Absent from an older server. */
  evidence_ids?: Record<string, string>;
  /** The finding ids to fix first, worst first. Dismissed ones are left out. */
  fix_first?: string[];
  /** Present once the scan has ended and there is something to download. */
  download?: ScanDownload;
  /** What the USER decided about a finding, keyed by finding id. Kept apart
   *  from the findings so the scanner's own record is never edited. */
  dispositions: Record<string, 'dismissed'>;
  /** One honest sentence about how the scan ended — never a bare "0 found". */
  summary: string;
  /** The scanner's write-up. Absent until it finishes a run. */
  report?: ScanReport;
  /** What the scanner says it did not reach. Empty when it covered the app. */
  caveats?: string[];
  /** Said only when the spending limit is what cut the scan short. */
  budget_note?: string;
}

export interface InstallState {
  state: 'absent' | 'installing' | 'ready' | 'failed';
  version: string;
  error: string;
}

export interface SubscriptionView {
  /** Whether a subscription sign-in has been completed. Never the token. */
  signed_in: boolean;
}

export interface ConnectionView {
  model: string;
  api_base: string;
  /** Whether a key is stored. The key itself is never sent to the browser. */
  has_key: boolean;
  uses_subscription: boolean;
  subscription: SubscriptionView;
  configured: boolean;
  install: InstallState;
  backend: { ok: boolean; reason: string; detail: string };
}

export interface CreateScanBody {
  port: number;
  mode: ScanMode;
  /** Omit to use the connected model. */
  model?: string;
  /** Null or omitted means no cap, exactly as the scanner has it. */
  budget_usd?: number | null;
  instruction?: string;
  /** Start even though the app was found turning the scanner away
   *  (`host_refused`, #1019) — the user's "Scan anyway". */
  scan_anyway?: boolean;
}

/**
 * The extra fields of a `host_refused` refusal (#1019): the app answers
 * requests addressed to localhost but turns away the scanner's. `summary`
 * is the sentence without the line to paste; `fix` is that line alone,
 * for a Copy button. The refusal's `error` carries both, for clients that
 * show only the sentence.
 */
export interface HostRefusal {
  summary: string;
  fix: string;
  framework?: string;
  settings_file?: string;
}

export const listScans = () => apiGet<{ scans: ScanSummary[] }>('/api/scans');

export const getScan = (id: string) => apiGet<ScanDetail>(`/api/scans/${id}`);

export const listScanTargets = () =>
  apiGet<{ targets: ScanTarget[] }>('/api/scans/targets');

export const createScan = (body: CreateScanBody) =>
  apiPost<{ scan_id: string; status: ScanStatus; target: ScanSummary['target'] }>(
    '/api/scans',
    body,
  );

export const stopScan = (id: string) =>
  apiPost<{ ok: true; status: ScanStatus }>(`/api/scans/${id}/stop`, {});

export const deleteScan = (id: string) =>
  apiDelete<{ ok: true; removed: boolean }>(`/api/scans/${id}`);

export const setFindingDisposition = (
  scanId: string,
  findingId: string,
  disposition: 'open' | 'dismissed',
) =>
  apiPost<{ ok: true; dispositions: Record<string, 'dismissed'> }>(
    `/api/scans/${scanId}/findings/${encodeURIComponent(findingId)}/disposition`,
    { disposition },
  );

/**
 * Save a scan's report and evidence as one zip.
 *
 * Fetched, not linked: a plain link would lose the sign-in header, and a
 * refusal would open as a page of JSON instead of a line beside the button.
 */
export async function downloadScan(id: string, filename: string): Promise<void> {
  const res = await apiRaw(`/api/scans/${id}/download`, { method: 'GET' });
  saveBlob(await res.blob(), filename);
}

export const getScanConnection = () =>
  apiGet<ConnectionView>('/api/scans/connection');

export const saveScanConnection = (body: {
  model?: string;
  api_key?: string;
  api_base?: string;
}) => apiPost<ConnectionView>('/api/scans/connection', body);

export const clearScanConnection = () =>
  apiDelete<ConnectionView>('/api/scans/connection');

/**
 * Signing in to a subscription is four calls, not one: the user completes it
 * in their OWN browser, so the workspace hands over a link, waits for them to
 * paste back where they landed, and polls until the scanner confirms it.
 */
export const startScanSignIn = () =>
  apiPost<{ url: string; in_progress: boolean }>(
    '/api/scans/connection/signin/start',
    {},
  );

/** Forward what the user pasted. Single-use — nothing keeps a copy. */
export const submitScanSignIn = (redirect: string) =>
  apiPost<{ ok: true }>('/api/scans/connection/signin/submit', { redirect });

export const pollScanSignIn = () =>
  apiPost<{
    signed_in: boolean;
    in_progress: boolean;
    error?: string;
    connection?: ConnectionView;
  }>('/api/scans/connection/signin/poll', {});

export const cancelScanSignIn = () =>
  apiPost<{ ok: true }>('/api/scans/connection/signin/cancel', {});

export const signOutScanSubscription = () =>
  apiPost<{ ok: boolean; connection: ConnectionView }>(
    '/api/scans/connection/signout',
    {},
  );

export const testScanConnection = () =>
  apiPost<{ ok: boolean; detail: string }>('/api/scans/connection/test', {});

// ---- presentation helpers (pure; unit-tested) -----------------------------

/** A scan that is still working. Drives polling and the Stop button. */
export const isLiveScan = (s: { status: ScanStatus }): boolean =>
  s.status === 'running';

/** Severity order for display: worst first, unknown last but never hidden. */
export function severityRank(finding: Finding): number {
  const sev = severityOf(finding);
  return sev ? SEVERITIES.indexOf(sev) : SEVERITIES.length;
}

export function sortFindings(findings: Finding[]): Finding[] {
  return [...findings].sort(
    (a, b) => severityRank(a) - severityRank(b) || a.id.localeCompare(b.id),
  );
}

/**
 * What a scan's outcome should say in a list row.
 *
 * Never a bare count. Every way a scan can fail to reach the app produces an
 * empty findings list, identical to a genuine clean result, so a row that says
 * only "0" over a scan that never connected is actively misleading.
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
  // A finished scan is only an all-clear when the scanner says it got
  // through the app. It can finish, write its report, and separately record
  // that it ran out of room — and that row must not read as "you are fine".
  return scan.coverage?.complete === false
    ? 'Finished — but not all of the app was checked'
    : 'Finished — nothing found';
}

/** The message for a report that has just been written: where it is kept,
 *  when the backend says. */
export function reportSavedText(report: ScanReport): string {
  return report.location
    ? `The scanner’s report is ready. Saved to ${report.location}`
    : 'The scanner’s report is ready.';
}

/**
 * What an empty problems list says.
 *
 * A problem is listed only once the scanner has proven it, so a scan that
 * ended before finishing usually lists none. "No problems were recorded"
 * over one of those reads as an all-clear for a scan that never got that far.
 */
export function emptyFindingsText(scan: {
  status: ScanStatus;
  coverage?: ScanCoverage;
  report?: ScanReport;
  usage?: ScanUsage;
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
  // Pointing at the report only when there is one: a scan that failed at
  // start never writes it, and pointing at nothing is a broken promise.
  return (
    'None confirmed before the scan ended. A problem is listed only once the ' +
    'scanner has proven it, so a scan that ends early often shows none.' +
    (scan.report ? ' The scanner’s report says what it did check.' : '')
  );
}

/** Money already spent, as the scanner reports it. */
export function spendLabel(scan: { usage?: ScanUsage; budget_usd: number | null }): string {
  const spent = scan.usage?.cost_usd ?? 0;
  const cap = scan.budget_usd;
  const spentText = `$${spent.toFixed(4)}`;
  return cap ? `${spentText} of $${cap.toFixed(2)}` : spentText;
}

/** Short relative age, e.g. "4m ago". */
export function agoLabel(ts: number, now: number = Date.now()): string {
  const secs = Math.max(0, Math.floor(now / 1000 - ts));
  if (secs < 60) return 'just now';
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

/** How long a scan ran (or has been running). */
export function durationLabel(scan: ScanSummary, now: number = Date.now()): string {
  const end = scan.ended_at ?? now / 1000;
  const secs = Math.max(0, Math.floor(end - scan.started_at));
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m`;
  return `${Math.floor(mins / 60)}h ${mins % 60}m`;
}

/**
 * What the scan is OF, in the user's terms: the app's name.
 *
 * Never a port (#1008) — a scan started today always records a name, so the
 * fallback only covers a record from before that. Never the address the
 * scanner reached it on either: an internal container address (172.17.0.1)
 * the user did not choose and cannot open.
 */
export function scanTitle(scan: { target: { name: string; port: number } }): string {
  return scan.target.name || 'Your app';
}

// ---- starting a scan (#1008) ----------------------------------------------

/** What the start card calls an app, whatever the server sends. */
export function targetLabel(target: Pick<ScanTarget, 'label' | 'name'>): string {
  return target.label || target.name || 'Your app';
}

/** One word for what an app is, beside its name. */
export function targetKindWord(kind: TargetKind | undefined): string {
  switch (kind) {
    case 'web':
      return 'Website';
    case 'http':
      return 'API';
    case 'tcp':
      return 'Service';
    default:
      return 'App';
  }
}

/**
 * The app the start card opens on: the one a Scan button was pressed for,
 * else the first the scanner can reach — the server's best guess, since it
 * sends the list best first — else the first.
 */
export function pickDefaultTarget(
  targets: ScanTarget[],
  requestedPort: number | null,
): ScanTarget | null {
  if (!targets.length) return null;
  const asked = requestedPort === null ? undefined : targets.find((t) => t.port === requestedPort);
  return asked ?? targets.find((t) => t.reachable) ?? targets[0];
}

/** The spending limits offered as one-tap choices. */
export const BUDGET_CHOICES = [2, 5, 20] as const;
/** The limit a scan starts with unless the user picks another. */
export const DEFAULT_BUDGET = 5;

/**
 * The typed spending limit as the API wants it, or `'invalid'`.
 *
 * `Number(budget)` was used directly once, and anything unparseable becomes
 * NaN -- which `JSON.stringify` writes as `null`, which the server reads as
 * "no cap". So "$5" (or a comma decimal separator) silently started an
 * uncapped scan, under helper text promising it would stop. The server's own
 * validator could not catch it either, because the bad value arrives as
 * `null` rather than as a bad number. A comma is accepted rather than
 * rejected: on a comma-decimal locale it is the correct way to type this.
 */
export function parseBudget(raw: string): number | null | 'invalid' {
  const text = raw.trim();
  if (text === '') return null;
  const value = Number(text.replace(',', '.'));
  return Number.isFinite(value) && value > 0 ? value : 'invalid';
}

/** "$5", or "$2.50" when there are cents. */
export function dollarsLabel(usd: number): string {
  return Number.isInteger(usd) ? `$${usd}` : `$${usd.toFixed(2)}`;
}

const MODE_SUMMARY: Record<ScanMode, string> = {
  quick: 'Quick check · about 5 min',
  standard: 'Standard scan · 30 to 60 min',
  deep: 'Deep scan · 1 to 4 hours',
};

/**
 * The one line under Start: what the scan will do, how long, and what it can
 * cost. The cost is always said here, because the limit itself sits under
 * "More options" — a hidden field must never hide the bill.
 */
export function scanSummaryLine(mode: ScanMode, budget: number | null): string {
  const cost = budget ? `stops at ${dollarsLabel(budget)}` : 'no spending limit';
  return `${MODE_SUMMARY[mode] ?? MODE_SUMMARY.quick} · ${cost}`;
}

/** "Quick scan", "Deep scan" — the depth as a phrase, without the estimate. */
export function modePhrase(mode: string): string {
  const word = (mode || 'quick').trim();
  return `${word.charAt(0).toUpperCase()}${word.slice(1).toLowerCase()} scan`;
}

/** "Started 13:56", or "Started Oct 17, 13:56" when it was not today. */
export function startedLabel(ts: number, now: Date = new Date()): string {
  const at = new Date(ts * 1000);
  const time = at.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  if (at.toDateString() === now.toDateString()) return `Started ${time}`;
  const day = at.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  return `Started ${day}, ${time}`;
}

/**
 * Dollars, as precise as the amount needs.
 *
 * Cents once there are cents to show; four places below that, because a
 * scan's first minute costs fractions of a cent and "$0.00" would read as
 * "this is free" while money is in fact being spent.
 */
export function moneyLabel(usd: number): string {
  const n = Number.isFinite(usd) ? Math.max(0, usd) : 0;
  return n >= 0.01 || n === 0 ? `$${n.toFixed(2)}` : `$${n.toFixed(4)}`;
}

/** How much of the budget is spent, 0..1, or null when there is no cap. */
export function budgetFraction(scan: { usage?: ScanUsage; budget_usd: number | null }): number | null {
  const cap = scan.budget_usd;
  if (!cap || cap <= 0) return null;
  const spent = scan.usage?.cost_usd ?? 0;
  return Math.min(1, Math.max(0, spent / cap));
}

/** The status pill, in words rather than the raw status. */
export const STATUS_LABELS: Record<ScanStatus, string> = {
  running: 'Scanning',
  done: 'Finished',
  stopped: 'Stopped',
  failed: 'Failed',
  interrupted: 'Cut short',
};

export type OutcomeTone = 'success' | 'neutral' | 'warn' | 'danger';

/** How a finished scan's outcome card leads, and what it offers next. */
export interface OutcomeView {
  tone: OutcomeTone;
  headline: string;
  /** `retry` after something went wrong, `again` after an ordinary end. */
  action: 'retry' | 'again' | null;
  /** Offer the model settings — only when the model is what failed. */
  settings: boolean;
}

/**
 * The outcome card for a finished scan, keyed by `end_reason`.
 *
 * Keyed by the server's code, never by the wording of `error`: a reason is
 * the scanner's own sentence and changes with every scanner version. A
 * record from a server too old to send a code falls back on its status.
 */
export function outcomeView(scan: {
  status: ScanStatus;
  end_reason?: EndReason | '';
  budget_usd: number | null;
  coverage?: ScanCoverage;
}): OutcomeView {
  switch (scan.end_reason) {
    case 'user_stopped':
      return { tone: 'neutral', headline: 'You stopped this scan', action: 'again', settings: false };
    case 'budget_reached':
      return {
        tone: 'warn',
        headline: scan.budget_usd
          ? `Reached its ${moneyLabel(scan.budget_usd)} spending limit`
          : 'Reached its spending limit',
        action: 'again',
        settings: false,
      };
    case 'provider_error':
      return { tone: 'danger', headline: 'Your AI model could not be used', action: 'retry', settings: true };
    case 'scanner_error':
      return { tone: 'danger', headline: 'The scanner ran into a problem', action: 'retry', settings: false };
    case 'process_vanished':
      return { tone: 'warn', headline: 'The scanner stopped unexpectedly', action: 'retry', settings: false };
    case 'workspace_restarted':
      return { tone: 'warn', headline: 'The workspace restarted mid-scan', action: 'again', settings: false };
    case 'lost_track':
      return { tone: 'danger', headline: 'Lost track of this scan', action: 'retry', settings: false };
  }
  if (scan.status === 'done') {
    // Finishing is not an all-clear when the scanner says it ran out of room.
    return scan.coverage?.complete === false
      ? { tone: 'warn', headline: 'Finished, but not all of the app was checked', action: 'again', settings: false }
      : { tone: 'success', headline: 'Scan finished', action: null, settings: false };
  }
  if (scan.status === 'failed') {
    return { tone: 'danger', headline: 'The scan could not run', action: 'retry', settings: false };
  }
  if (scan.status === 'interrupted') {
    return { tone: 'warn', headline: 'The scan was cut short', action: 'retry', settings: false };
  }
  return { tone: 'neutral', headline: 'The scan stopped early', action: 'again', settings: false };
}

/**
 * The same scan again, as a create request.
 *
 * The model is left out on purpose: a retry after a model failure must use
 * whatever the user has fixed in their settings since, not the model that
 * just failed.
 */
export function retryBody(scan: {
  target: { port: number };
  mode: ScanMode;
  budget_usd: number | null;
  instruction: string;
}): CreateScanBody {
  return {
    port: scan.target.port,
    mode: scan.mode,
    budget_usd: scan.budget_usd,
    instruction: scan.instruction ?? '',
  };
}

/** The parts of a finding the detail pane leads with, each in its own place. */
const LEAD_KEYS = ['impact', 'evidence', 'poc_description', 'poc_script_code', 'remediation_steps'];

/**
 * The rest of what the scanner wrote about a finding, in reading order.
 *
 * Shown under "More detail". Anything the scanner reports that is listed
 * nowhere here is still rendered after these, so a new field appears rather
 * than vanishing.
 */
export const MORE_SECTIONS: { key: string; label: string }[] = [
  { key: 'description', label: 'What it is' },
  { key: 'technical_analysis', label: 'Technical detail' },
  { key: 'fix_verification', label: 'How to check the fix' },
  { key: 'counterevidence', label: 'Evidence against' },
  { key: 'confidence_rationale', label: 'Why this confidence' },
  { key: 'severity_change_conditions', label: 'What would change the severity' },
  { key: 'assumptions', label: 'Assumptions' },
];

/** Short facts beside a finding's title. The endpoint leads them; see
 *  `findingWhere`. */
export const HEAD_FACTS: { key: string; label: string }[] = [
  { key: 'cvss', label: 'CVSS' },
  { key: 'cwe', label: 'CWE' },
];

/** Short facts kept under "More detail". */
export const MORE_FACTS: { key: string; label: string }[] = [
  { key: 'cve', label: 'CVE' },
  { key: 'confidence', label: 'Confidence' },
  { key: 'fix_effort', label: 'Fix effort' },
];

/** Keys already rendered elsewhere, so the generic tail does not repeat them. */
const RENDERED = new Set<string>([
  'id', 'title', 'severity', 'timestamp', 'updated_at', 'target',
  'agent_id', 'agent_name', 'update_history', 'http_exchange_ids',
  'endpoint', 'method',
  ...LEAD_KEYS,
  ...[...MORE_SECTIONS, ...HEAD_FACTS, ...MORE_FACTS].map((row) => row.key),
]);

/** Anything the scanner reported that this UI has no specific place for. */
export function extraFields(finding: Finding): { key: string; value: string }[] {
  return Object.entries(finding)
    .filter(([k, v]) => !RENDERED.has(k) && v !== null && v !== '' && v !== undefined)
    .map(([key, value]) => ({
      key,
      value: typeof value === 'string' ? value : JSON.stringify(value, null, 2),
    }));
}

/** One field of a finding as text, whatever shape the scanner sent. */
export function fieldText(value: unknown): string {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

/** A finding's severity as one of ours, or '' for anything else. */
export function severityOf(finding: Finding): Severity | '' {
  const sev = (finding.severity || '').toLowerCase() as Severity;
  return SEVERITIES.includes(sev) ? sev : '';
}

/** The severity in words. Never colour alone: it is read out, and printed. */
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
 * Findings as the page lists them: the open ones worst first, then the ones
 * the user dismissed. Dismissed findings are set apart, never hidden.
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

const FENCE_RE = /^\s*(`{3,}|~{3,})[\w+#.-]*[ \t]*\r?\n([\s\S]*?)\r?\n?\1\s*$/;

/**
 * A script without the code fence a model wraps it in.
 *
 * Shown or copied as written, the fence becomes part of the script and
 * breaks it when pasted into a terminal.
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
