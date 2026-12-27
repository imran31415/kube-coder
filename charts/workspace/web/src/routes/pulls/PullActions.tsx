import { useRef, useState } from 'preact/hooks';
import {
  mergePull,
  pullErrorFrom,
  rerunFailedChecks,
  safeHref,
  type Changed,
  type MergeMethod,
  type Pull,
  type PullError,
} from '../../api/pulls';
import { Modal } from '../../components/Modal';
import { MutatorOnly } from '../../components/MutatorOnly';
import { PullErrorLine } from '../../components/PrStatus';
import { Button } from '../../components/primitives/Button';

/** Labels that merge without a second look at what is in the way. */
const MERGE_WITHOUT_ASKING = new Set(['ready', 'no_checks']);

const METHODS: { value: MergeMethod; label: string; hint: string }[] = [
  { value: 'squash', label: 'Squash and merge', hint: 'One commit with all the changes.' },
  { value: 'merge', label: 'Merge commit', hint: 'Every commit, joined by a merge commit.' },
  { value: 'rebase', label: 'Rebase and merge', hint: 'Every commit, moved on top of the base.' },
];

/** A failed change in one short line. Anything the server did not word
 *  itself (offline, timed out) must not read as "could not load". */
function changeErrorFrom(e: unknown): PullError {
  const error = pullErrorFrom(e);
  return error.code === 'unreachable' ? { ...error, message: 'It did not go through.' } : error;
}

/** What a re-run did, in one line: all of it, or how much of it. */
export function rerunDone({ started, total }: Changed): string {
  if (started === undefined || total === undefined || started >= total) return 'Started again.';
  return `Started ${started} of ${total} again. GitHub did not start the rest.`;
}

/**
 * The two things this page changes on GitHub: run the failed checks again,
 * and merge. Each button is there only when it can do something.
 * `onChanged` runs after every attempt, so the status above shows what
 * GitHub says now, whether or not the change went through.
 */
export function PullActions({ pull, onChanged }: { pull: Pull; onChanged: () => void }) {
  const [busy, setBusy] = useState<'rerun' | 'merge' | null>(null);
  const [choosing, setChoosing] = useState(false);
  const [result, setResult] = useState<{ text?: string; error?: PullError } | null>(null);
  const last = useRef<() => void>(() => {});

  const run = (what: 'rerun' | 'merge', act: () => Promise<Changed>, done: (r: Changed) => string) => {
    const attempt = async () => {
      setBusy(what);
      setResult(null);
      try {
        setResult({ text: done(await act()) });
      } catch (e) {
        setResult({ error: changeErrorFrom(e) });
      } finally {
        setBusy(null);
        onChanged();
      }
    };
    last.current = () => void attempt();
    void attempt();
  };

  const canRerun = pull.checks.failed > 0;
  // null means GitHub is still working it out: let the user try, and let
  // GitHub answer.
  const canMerge = pull.merge.can_merge !== false;
  if (!canRerun && !canMerge) return null;

  return (
    <MutatorOnly>
      <div class="pulls-fix">
        {canRerun && (
          <Button
            disabled={busy !== null}
            onClick={() =>
              run('rerun', () => rerunFailedChecks(pull.repo, pull.number), rerunDone)
            }
          >
            {busy === 'rerun' ? 'Starting…' : 'Run failed checks again'}
          </Button>
        )}
        {canMerge && (
          <Button
            variant={MERGE_WITHOUT_ASKING.has(pull.label) ? 'primary' : 'secondary'}
            disabled={busy !== null}
            onClick={() => setChoosing(true)}
          >
            {busy === 'merge' ? 'Merging…' : 'Merge'}
          </Button>
        )}
        {result?.text && (
          <span class="muted" role="status">
            {result.text}
          </span>
        )}
        {result?.error && (
          <PullErrorLine
            error={result.error}
            link={safeHref(pull.url) ?? undefined}
            onRetry={() => last.current()}
          />
        )}
      </div>
      <MergeDialog
        pull={pull}
        open={choosing}
        onClose={() => setChoosing(false)}
        onMerge={(method) => {
          setChoosing(false);
          run('merge', () => mergePull(pull.repo, pull.number, pull.head_sha, method), () => 'Merged.');
        }}
      />
    </MutatorOnly>
  );
}

function MergeDialog({
  pull,
  open,
  onClose,
  onMerge,
}: {
  pull: Pull;
  open: boolean;
  onClose: () => void;
  onMerge: (method: MergeMethod) => void;
}) {
  const [method, setMethod] = useState<MergeMethod>('squash');
  // What is in the way, said once more before it is merged over.
  const warning = MERGE_WITHOUT_ASKING.has(pull.label)
    ? ''
    : [pull.label_text, pull.note || pull.summary].filter(Boolean).join('. ');

  return (
    <Modal open={open} onClose={onClose} labelledBy="pulls-merge-title">
      <h2 id="pulls-merge-title" class="pulls-merge-title">
        Merge #{pull.number} into {pull.base}
      </h2>
      {warning && <p class="pulls-merge-warning">{warning}</p>}
      <fieldset class="pulls-merge-methods">
        <legend class="sr-only">How to merge</legend>
        {METHODS.map((m) => (
          <label key={m.value} class="pulls-merge-method">
            <input
              type="radio"
              name="pulls-merge-method"
              checked={method === m.value}
              onChange={() => setMethod(m.value)}
            />
            <span>
              <span class="pulls-merge-method-name">{m.label}</span>
              <span class="muted">{m.hint}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <div class="pulls-merge-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" onClick={() => onMerge(method)}>
          {warning ? 'Merge anyway' : 'Merge'}
        </Button>
      </div>
    </Modal>
  );
}
