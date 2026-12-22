import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { MutatorOnly } from '../../components/MutatorOnly';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { useEffect, useRef, useState } from 'preact/hooks';
import { navigate } from '../../store/router';
import {
  STATUS_LABELS,
  budgetFraction,
  durationLabel,
  emptyFindingsText,
  groupFindings,
  isLiveScan,
  modePhrase,
  moneyLabel,
  scanTitle,
  startedLabel,
  type ScanCounts,
  type ScanDetail,
} from '../../api/scans';
import { remove, stop } from '../../store/scans';
import { FindingDetail } from './FindingDetail';
import { FindingList } from './FindingList';
import { ScanActions } from './ScanActions';
import { ScanOutcome } from './ScanOutcome';
import { ScanReportPanel } from './ScanReportPanel';
import { SeverityCounts } from './SeverityCounts';

const STATUS_TONE: Record<string, 'info' | 'success' | 'warn' | 'danger'> = {
  running: 'info',
  done: 'success',
  stopped: 'warn',
  interrupted: 'warn',
  failed: 'danger',
};

/**
 * Bring the picked finding on screen when it starts below the middle of it
 * or above its top: under the list on a narrow screen, or scrolled past on
 * a wide one. Where it sits decides, not the screen's width, because the
 * layout stacks by the room it has.
 */
function reveal(detail: HTMLElement | null) {
  if (!detail) return;
  const { top } = detail.getBoundingClientRect();
  if (top < 0 || top > window.innerHeight / 2) detail.scrollIntoView?.({ block: 'start' });
}

/**
 * One scan: which app, how it ended, what it found, and the proof (#726).
 *
 * Once a scan has ended this page is its report: a summary, the counts, and
 * every finding with its evidence, with one button to take it all away as a
 * file. The page leads with the app's name and keeps the address the scanner
 * used out of sight: it is an internal container address the user never
 * chose and cannot open, so it lives under "Scan details" for whoever is
 * debugging.
 *
 * The findings list is the same component whether the scan is running or
 * finished — they arrive as the scanner confirms them, so a scan in progress
 * is not a spinner with a result at the end but a list that fills in. That is
 * the difference between a multi-hour job you can watch and one you can only
 * wait for.
 */
export function ScanLive({ scan }: { scan: ScanDetail }) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [notesOpen, setNotesOpen] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const report = scan.report;
  const live = isLiveScan(scan);
  const counts: ScanCounts =
    scan.counts ?? { critical: 0, high: 0, medium: 0, low: 0, other: 0, total: 0 };
  const dispositions = scan.dispositions ?? {};
  const { open, dismissed } = groupFindings(scan.findings ?? [], dispositions);
  const findings = [...open, ...dismissed];
  // Until the user picks one, the worst open finding is the one shown.
  const selected = findings.find((f) => f.id === picked) ?? findings[0];
  const title = scanTitle(scan);

  // Hold on to the finding that is on screen. Without this, a worse one
  // arriving mid-scan would replace it under whoever is reading.
  useEffect(() => {
    if (selected && selected.id !== picked) setPicked(selected.id);
  }, [selected?.id, picked]);

  function show(findingId: string) {
    setPicked(findingId);
    reveal(detailRef.current);
  }

  async function confirmAndStop() {
    setConfirmStop(false);
    setStopping(true);
    try {
      await stop(scan.id);
    } finally {
      setStopping(false);
    }
  }

  return (
    <div class={report && notesOpen ? 'scan-layout has-report' : 'scan-layout'}>
      <div class="security-detail">
        <header class="security-detail-head">
          <div>
            <h2 class="scan-title">
              <span>{title}</span>
              {live ? (
                <span class="scan-live">
                  <span class="scan-pulse" aria-hidden="true" />
                  Scanning
                </span>
              ) : (
                <Pill tone={STATUS_TONE[scan.status] ?? 'neutral'}>
                  {STATUS_LABELS[scan.status] ?? scan.status}
                </Pill>
              )}
            </h2>
            <p class="scan-sub">
              <span>{modePhrase(scan.mode)}</span>
              <span>{startedLabel(scan.started_at)}</span>
              {live ? null : (
                <>
                  <span>Took {durationLabel(scan)}</span>
                  <span>{moneyLabel(scan.usage?.cost_usd ?? 0)} spent</span>
                </>
              )}
            </p>
          </div>
          <div class="security-detail-actions">
            {live ? (
              <MutatorOnly>
                {/* Disabled while the request is out: the scanner gets several
                    seconds to exit cleanly, and a button that still looks
                    pressable then invites a second press. */}
                <Button
                  variant="danger"
                  disabled={stopping}
                  onClick={() => setConfirmStop(true)}
                >
                  {stopping ? 'Stopping…' : 'Stop scan'}
                </Button>
              </MutatorOnly>
            ) : (
              <MutatorOnly>
                <ScanActions scan={scan} />
                <Button variant="ghost" onClick={() => setConfirmDelete(true)}>
                  Delete
                </Button>
              </MutatorOnly>
            )}
          </div>
        </header>

        {live ? (
          <LiveStats scan={scan} found={counts.total} />
        ) : (
          /* Never a bare count: every failure mode here yields an empty list,
             so a finished scan says how it ended and why, high on the page.
             The numbers sit beside that sentence, never in place of it. */
          <div class={counts.total ? 'scan-summary has-counts' : 'scan-summary'}>
            <ScanOutcome
              scan={scan}
              hideCaveats={counts.total > 0}
              onPick={show}
              onShowNotes={report && !notesOpen ? () => setNotesOpen(true) : undefined}
            />
            {counts.total ? (
              <SeverityCounts counts={counts} caveats={scan.caveats ?? []} />
            ) : null}
          </div>
        )}

        {/* What the spending figure MEANT. The figure alone does not say that
            the scanner stops short of the cap, so a scan that ended on budget
            reads as one that simply finished. */}
        {scan.budget_note ? (
          <p class="scan-budget-note">{scan.budget_note}</p>
        ) : null}

        <section class="security-findings">
          <h3>Findings and evidence</h3>
          {selected ? (
            <div class="finding-split">
              <FindingList
                open={open}
                dismissed={dismissed}
                evidenceIds={scan.evidence_ids ?? {}}
                selectedId={selected.id}
                onSelect={show}
              />
              <div class="finding-split-detail" ref={detailRef}>
                <FindingDetail
                  scanId={scan.id}
                  finding={selected}
                  dismissed={dispositions[selected.id] === 'dismissed'}
                  evidenceId={scan.evidence_ids?.[selected.id]}
                  inDownload={Boolean(scan.download)}
                />
              </div>
            </div>
          ) : (
            <p class="scan-empty">{emptyFindingsText(scan)}</p>
          )}
        </section>

        <details class="scan-details">
          <summary>Scan details</summary>
          <dl>
            <div>
              <dt>Depth</dt>
              <dd>{modePhrase(scan.mode)}</dd>
            </div>
            <div>
              <dt>Model</dt>
              <dd class="mono">{scan.model}</dd>
            </div>
            <div>
              <dt>Budget</dt>
              <dd>
                {scan.budget_usd
                  ? `${moneyLabel(scan.budget_usd)} (stops automatically)`
                  : 'No cap'}
              </dd>
            </div>
            <div>
              <dt>Address scanned</dt>
              <dd class="mono">{scan.target.url}</dd>
            </div>
          </dl>
        </details>
      </div>

      {/* The scanner's own write-up, opened from the outcome card. Beside the
          scan rather than under it, so it can be read alongside the findings
          it explains. */}
      {report && notesOpen ? (
        <ScanReportPanel report={report} onClose={() => setNotesOpen(false)} />
      ) : null}

      <ConfirmDialog
        open={confirmDelete}
        title="Delete this scan?"
        body={
          report || scan.download
            ? 'Its findings and its saved report will be removed from this workspace. This cannot be undone.'
            : 'Its findings will be removed from this workspace. This cannot be undone.'
        }
        confirmLabel="Delete"
        destructive
        onCancel={() => setConfirmDelete(false)}
        onConfirm={() => {
          setConfirmDelete(false);
          void remove(scan.id).then(() => navigate('/security'));
        }}
      />

      <ConfirmDialog
        open={confirmStop}
        title="Stop this scan?"
        body="Anything found so far is kept. The rest of the app will not be checked, and a stopped scan cannot be resumed."
        confirmLabel="Stop scan"
        destructive
        onCancel={() => setConfirmStop(false)}
        onConfirm={() => void confirmAndStop()}
      />
    </div>
  );
}

/** A running scan in three numbers: found so far, time, and money. */
function LiveStats({ scan, found }: { scan: ScanDetail; found: number }) {
  const fraction = budgetFraction(scan);
  return (
    <dl class="scan-stats" aria-label="Progress">
      <div>
        <dt>Problems found</dt>
        <dd class={found ? 'is-problem' : undefined}>{found}</dd>
      </div>
      <div>
        <dt>Running for</dt>
        <dd>{durationLabel(scan)}</dd>
      </div>
      <div>
        <dt>Spent</dt>
        <dd>
          {moneyLabel(scan.usage?.cost_usd ?? 0)}
          {scan.budget_usd ? (
            <small> of {moneyLabel(scan.budget_usd)}</small>
          ) : null}
        </dd>
        {fraction !== null ? (
          <div
            class="scan-meter"
            role="meter"
            aria-label="Budget used"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(fraction * 100)}
          >
            <span style={{ width: `${fraction * 100}%` }} />
          </div>
        ) : (
          <small class="muted">No budget cap</small>
        )}
      </div>
    </dl>
  );
}
