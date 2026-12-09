import { useState } from 'preact/hooks';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { targetKindWord, targetLabel, type ScanTarget } from '../../api/scans';

/**
 * Which app a scan will check (#1008).
 *
 * The workspace finds the app and picks it; this only shows the choice, by
 * name. No port, no address: those are the server's business. "Change"
 * appears only when there is a real choice to make.
 */

/** Before the first list arrives (`loaded` false), and while nothing is
 *  running. The list re-checks on its own, so the app appears here without
 *  a reload — this is a wait, not a dead end. */
export function AppSearching({ loaded }: { loaded: boolean }) {
  return (
    <div class="scan-waiting" role="status">
      <span class="scan-pulse" aria-hidden="true" />
      <div class="scan-waiting-text">
        <p class="scan-waiting-title">
          {loaded ? 'Waiting for your app' : 'Looking for your app…'}
        </p>
        {loaded ? (
          <p class="scan-waiting-hint">Start your app and it shows up here by itself.</p>
        ) : null}
      </div>
    </div>
  );
}

export function AppPicker({
  targets,
  selected,
  onSelect,
}: {
  targets: ScanTarget[];
  selected: ScanTarget;
  onSelect: (port: number) => void;
}) {
  const [choosing, setChoosing] = useState(false);
  const several = targets.length > 1;

  return (
    <div class="scan-app">
      <div class="scan-app-head">
        <span class="scan-app-icon" aria-hidden="true">
          <Icon name="apps" size={18} />
        </span>
        <div class="scan-app-meta">
          <p class="scan-app-name">{targetLabel(selected)}</p>
          <p class={`scan-app-status ${selected.reachable ? 'is-ready' : 'is-blocked'}`}>
            {targetKindWord(selected.kind)} ·{' '}
            {selected.reachable ? 'ready to scan' : 'can’t be reached'}
          </p>
        </div>
        {several ? (
          <Button
            variant="ghost"
            size="sm"
            aria-expanded={choosing}
            aria-controls="scan-app-list"
            onClick={() => setChoosing(!choosing)}
          >
            {choosing ? 'Done' : 'Change'}
          </Button>
        ) : null}
      </div>

      {!selected.reachable && selected.reason ? (
        <p class="scan-app-reason">{selected.reason}</p>
      ) : null}

      {several && choosing ? (
        <fieldset id="scan-app-list" class="scan-app-list">
          <legend class="sr-only">Which app to scan</legend>
          {targets.map((t) => (
            <label key={t.port} class="scan-app-option">
              <input
                type="radio"
                name="scan-app"
                checked={t.port === selected.port}
                onChange={() => {
                  onSelect(t.port);
                  setChoosing(false);
                }}
              />
              <span class="scan-app-option-name">{targetLabel(t)}</span>
              <span class="scan-app-option-kind">{targetKindWord(t.kind)}</span>
            </label>
          ))}
        </fieldset>
      ) : null}
    </div>
  );
}
