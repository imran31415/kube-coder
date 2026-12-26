import { useEffect, useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { MutatorOnly } from '../../components/MutatorOnly';
import { navigate } from '../../store/router';
import {
  DEFAULT_BUDGET,
  parseBudget,
  pickDefaultTarget,
  scanSummaryLine,
  type HostRefusal,
} from '../../api/scans';
import {
  beginScan,
  connection,
  connectionResult,
  errorCode,
  hostRefusal,
  loadTargets,
  openModelSettings,
  requestedPort,
  targets,
  targetsLoaded,
} from '../../store/scans';
import { AppPicker, AppSearching } from './AppPicker';
import { ScanOptions, type ScanOptionsValue } from './ScanOptions';
import { writeClipboard } from '../../util/clipboard';

/**
 * Start a scan: one card (#726, simplified in #1008).
 *
 * The workspace finds the app and picks it; the user presses Start. Ports
 * and addresses never appear — the server ranks the apps and reaches each
 * one however it must. What a scan costs is still never hidden: the line
 * under Start says the depth, the time and the spending limit, even with
 * "More options" closed.
 *
 * The server refuses anything that cannot run (an app that stopped, one the
 * scanner cannot reach, an unknown model), and that refusal is shown beside
 * the button that was pressed, with the button offering to try again.
 *
 * One refusal comes with its fix (#1019): an app that only answers visits
 * addressed to localhost — Django with its default settings — would turn
 * every scanner request away, so a scan would run, cost money and test
 * nothing. The card shows the exact line to add, with Copy, and "Scan anyway"
 * in case the check is wrong.
 */

/** How often the app list is re-read while the card is on screen: an app
 *  started a moment ago appears without a reload, and one that stopped
 *  drops out before it can be picked. */
export const TARGET_POLL_MS = 5000;

const DEFAULT_OPTIONS: ScanOptionsValue = {
  mode: 'quick',
  budget: String(DEFAULT_BUDGET),
  customBudget: false,
  instruction: '',
};

export function ScanForm() {
  const [chosenPort, setChosenPort] = useState<number | null>(null);
  const [options, setOptions] = useState<ScanOptionsValue>(DEFAULT_OPTIONS);
  const [starting, setStarting] = useState(false);
  const [failure, setFailure] = useState<{
    message: string;
    code: string;
    host: HostRefusal | null;
  } | null>(null);

  useEffect(() => {
    void loadTargets();
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      void loadTargets();
    }, TARGET_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);

  const rows = targets.value;

  // A Scan button elsewhere asked for one app. Taken once, then forgotten,
  // so a later visit is not still aimed at an app the user has moved on from.
  useEffect(() => {
    const asked = requestedPort.value;
    if (asked === null || !rows.length) return;
    if (rows.some((t) => t.port === asked)) setChosenPort(asked);
    requestedPort.value = null;
  }, [rows, requestedPort.value]);

  // The user's own pick while it is still running; otherwise the server's
  // best guess. Never a stale pick of an app that has stopped.
  const selected =
    rows.find((t) => t.port === chosenPort) ?? pickDefaultTarget(rows, requestedPort.value);

  if (!selected) {
    return (
      <section class="scan-start">
        <h2>Scan your app</h2>
        <div class="scan-start-card">
          <AppSearching loaded={targetsLoaded.value} />
        </div>
      </section>
    );
  }

  const conn = connection.value;
  const parsedBudget = parseBudget(options.budget);
  const budgetInvalid = parsedBudget === 'invalid';
  const settingUp = conn?.install?.state === 'installing';
  const ready = !!conn?.configured && !settingUp && selected.reachable && !budgetInvalid;

  async function start(scanAnyway: boolean) {
    // `ready` already rules out a bad spending limit.
    if (!selected || !ready || starting) return;
    setStarting(true);
    setFailure(null);
    try {
      const id = await beginScan({
        port: selected.port,
        mode: options.mode,
        budget_usd: parsedBudget,
        instruction: options.instruction.trim(),
        ...(scanAnyway ? { scan_anyway: true } : {}),
      });
      navigate(`/security/${id}`);
    } catch (err) {
      setFailure({
        message: err instanceof Error ? err.message : String(err),
        code: errorCode(err),
        host: hostRefusal(err),
      });
    } finally {
      setStarting(false);
    }
  }

  function submit(e: Event) {
    e.preventDefault();
    void start(false);
  }

  return (
    <section class="scan-start">
      <h2>Scan your app</h2>
      <form class="scan-start-card" onSubmit={submit}>
        <AppPicker
          targets={rows}
          selected={selected}
          onSelect={(port) => {
            setChosenPort(port);
            setFailure(null);
          }}
        />

        <ModelStatus />

        <div class="scan-go">
          <MutatorOnly>
            <Button
              type="submit"
              variant="primary"
              size="lg"
              disabled={!ready || starting}
              aria-busy={starting}
            >
              <Icon name="play" size={14} />
              <span>{starting ? 'Starting…' : failure ? 'Try again' : 'Start scan'}</span>
            </Button>
          </MutatorOnly>
          <p class={`scan-summary${budgetInvalid ? ' is-warn' : ''}`}>
            {budgetInvalid
              ? 'Check the spending limit under More options.'
              : scanSummaryLine(options.mode, parsedBudget)}
          </p>
        </div>

        {failure?.host ? (
          <HostRefusedNote
            refusal={failure.host}
            starting={starting}
            onScanAnyway={() => void start(true)}
          />
        ) : failure ? (
          <div class="scan-start-error" role="alert">
            <p>{failure.message}</p>
            {/* The fix for a refused model name is in one place (#886). */}
            {failure.code === 'model_invalid' ? (
              <Button size="sm" onClick={openModelSettings}>
                Model settings
              </Button>
            ) : null}
          </div>
        ) : null}

        {conn && !conn.configured ? <p class="scan-note">Connect a model first.</p> : null}

        <ScanOptions
          value={options}
          onChange={(next) => setOptions((prev) => ({ ...prev, ...next }))}
        />

        <p class="scan-note">Only scan apps you own. A scan sends real attack traffic.</p>
      </form>
    </section>
  );
}

/**
 * The app turns the scanner away (#1019): one sentence, the exact line to
 * add with a Copy button, and "Scan anyway" in case the check is wrong.
 * After the line is added, the main button ("Try again") starts the scan.
 */
function HostRefusedNote({
  refusal,
  starting,
  onScanAnyway,
}: {
  refusal: HostRefusal;
  starting: boolean;
  onScanAnyway: () => void;
}) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await writeClipboard(refusal.fix);
      setCopied(true);
    } catch {
      /* no clipboard (an insecure origin): the line is on screen to select */
    }
  }
  return (
    <div class="scan-start-error scan-host-refused" role="alert">
      <p>{refusal.summary}</p>
      <div class="scan-fix-line">
        <code>{refusal.fix}</code>
        <Button size="sm" onClick={() => void copy()} aria-label="Copy the line">
          <Icon name={copied ? 'check' : 'copy'} size={12} />
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </Button>
      </div>
      <MutatorOnly>
        <Button size="sm" variant="ghost" disabled={starting} onClick={onScanAnyway}>
          Scan anyway
        </Button>
      </MutatorOnly>
    </div>
  );
}

/**
 * Whether the connected model can actually scan, said above Start.
 *
 * On a first connect, Save replaces the form that showed the install and the
 * connection check with this one — so both used to vanish, and a model that
 * failed its check went straight to a failed scan (#886). Nothing here blocks
 * a scan except the install: a provider that was busy a minute ago may not
 * be now, and the server refuses a model name the scanner would reject.
 */
function ModelStatus() {
  const install = connection.value?.install;
  const check = connectionResult.value;
  if (install?.state === 'installing') {
    return (
      <p class="security-install security-install-installing" role="status">
        Setting up the scanner in this workspace. This happens once and takes a
        few minutes; you can start a scan as soon as it is done.
      </p>
    );
  }
  const problem =
    install?.state === 'failed'
      ? `The scanner could not be set up: ${install.error}`
      : check && !check.ok
        ? `Your model did not pass its connection check. ${check.detail}`
        : '';
  if (!problem) return null;
  return (
    <div class="security-result is-bad security-status" role="alert">
      <p>{problem}</p>
      <Button type="button" size="sm" onClick={openModelSettings}>
        Model settings
      </Button>
    </div>
  );
}
