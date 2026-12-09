import { Input } from '../../components/primitives/Input';
import {
  BUDGET_CHOICES,
  dollarsLabel,
  parseBudget,
  type ScanMode,
} from '../../api/scans';

/**
 * "More options" under Start (#1008): how thorough, where to stop spending,
 * and what to focus on. Closed by default — the defaults are a quick check
 * that stops at $5, and the line under Start always says what the choice is,
 * so nothing here has to be opened to know what a scan will cost.
 *
 * Every choice is a native radio input styled as a segment or chip, so the
 * keyboard and screen readers work without any extra code.
 */

export interface ScanOptionsValue {
  mode: ScanMode;
  /** As typed: a chip writes its amount here, Custom lets the user type. */
  budget: string;
  /** Custom is chosen, so the amount field is shown. */
  customBudget: boolean;
  instruction: string;
}

const MODE_NAMES: Record<ScanMode, string> = {
  quick: 'Quick',
  standard: 'Standard',
  deep: 'Deep',
};

const MODES = Object.keys(MODE_NAMES) as ScanMode[];

export function ScanOptions({
  value,
  onChange,
}: {
  value: ScanOptionsValue;
  onChange: (next: Partial<ScanOptionsValue>) => void;
}) {
  return (
    <details class="scan-options">
      <summary>More options</summary>
      <div class="scan-options-body">
        <fieldset class="scan-option">
          <legend>How thorough</legend>
          <div class="scan-segment">
            {MODES.map((m) => (
              <label key={m} class="scan-segment-item">
                <input
                  type="radio"
                  name="scan-mode"
                  checked={value.mode === m}
                  onChange={() => onChange({ mode: m })}
                />
                <span>{MODE_NAMES[m]}</span>
              </label>
            ))}
          </div>
        </fieldset>

        <fieldset class="scan-option">
          <legend>Stop spending at</legend>
          <div class="scan-chips">
            {BUDGET_CHOICES.map((usd) => (
              <label key={usd} class="scan-chip">
                <input
                  type="radio"
                  name="scan-budget"
                  checked={!value.customBudget && value.budget === String(usd)}
                  onChange={() => onChange({ budget: String(usd), customBudget: false })}
                />
                <span>{dollarsLabel(usd)}</span>
              </label>
            ))}
            <label class="scan-chip">
              <input
                type="radio"
                name="scan-budget"
                checked={value.customBudget}
                onChange={() => onChange({ customBudget: true })}
              />
              <span>Custom</span>
            </label>
          </div>
          {value.customBudget ? <CustomBudget value={value.budget} onChange={onChange} /> : null}
        </fieldset>

        <label class="scan-option">
          <span class="scan-option-label">
            Focus on <span class="scan-option-optional">(optional)</span>
          </span>
          <Input
            fullWidth
            value={value.instruction}
            placeholder="e.g. the login and checkout pages"
            onInput={(e) => onChange({ instruction: (e.target as HTMLInputElement).value })}
          />
        </label>

        <p class="scan-note">
          Your AI provider sees what the scanner sends and receives while it works.
        </p>
      </div>
    </details>
  );
}

/** Any amount, or empty for no limit — said plainly, because an uncapped
 *  deep scan is an open-ended bill in the user's own account. */
function CustomBudget({
  value,
  onChange,
}: {
  value: string;
  onChange: (next: Partial<ScanOptionsValue>) => void;
}) {
  const parsed = parseBudget(value);
  const hint =
    parsed === 'invalid'
      ? 'Enter an amount like 5 or 2.50, or leave it empty for no limit.'
      : parsed === null
        ? 'With no limit the scan runs until it finishes. A deep scan can take hours and spend accordingly.'
        : 'The scan stops cleanly when it reaches this much.';
  // The hint sits outside the label and is linked to the field, so a screen
  // reader names the field in four words and reads the hint after it.
  return (
    <div class="scan-custom-budget">
      <label>
        <span class="sr-only">Spending limit in US dollars</span>
        <Input
          fullWidth
          value={value}
          inputMode="decimal"
          placeholder="No limit"
          aria-describedby="scan-budget-hint"
          onInput={(e) => onChange({ budget: (e.target as HTMLInputElement).value })}
        />
      </label>
      <small
        id="scan-budget-hint"
        class={parsed === 'invalid' || parsed === null ? 'is-warn' : ''}
      >
        {hint}
      </small>
    </div>
  );
}
