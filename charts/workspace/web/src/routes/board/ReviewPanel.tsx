import { useEffect, useRef, useState } from 'preact/hooks';
import {
  reviewGroups,
  reviewError,
  refreshReview,
  approveStaged,
  rejectStaged,
  sendBackStaged,
  editStaged,
  selectedBoardId,
  reviewFocusItemId,
  lastResumeOutcome,
  decisionPending,
  type DecisionKind,
} from '../../store/boards';
import { ConfirmDialog, PromptDialog } from '../../components/ConfirmDialog';
import { PrStatus } from '../../components/PrStatus';
import { repoFromPullUrl, safeHref, type Pull } from '../../api/pulls';
import { MutatorOnly } from '../../components/MutatorOnly';
import { dispositionLabel, evidenceValueLabel } from '../../api/boards';
import type {
  BoardPrInfo,
  ItemCloseResult,
  ReviewDelivery,
  ReviewWorktree,
  StagedAction,
  StagedRecord,
  VerificationSummary,
} from '../../api/boards';
import { navigate, routeHref } from '../../store/router';
import { diffStatLabel } from '../../util/worktree';

/**
 * The review queue (#588 Phase 6).
 *
 * The unit of review is the **staged action diff**, not a transcript. If a
 * decision needs the full agent log, the agent has not summarised well enough —
 * so a card carries the proposed writes, the reason, the evidence chips and a
 * deep link out to the real ticket, and nothing else.
 *
 * `needs_review` comes first because Mission Control puts `waiting` first for
 * the same reason: the group that needs a human is the one the page was opened
 * for. Groups that still hold a waiting card rise above fully decided ones, and
 * inside a group waiting cards come first, then ticket order (#704). All of
 * that is done server-side so the mobile card list agrees with this.
 */

/** What a card says about itself while its decision is in flight. */
const PENDING_LABEL: Record<DecisionKind, string> = {
  approve: 'Approving…',
  reject: 'Rejecting…',
  send_back: 'Sending back…',
  edit: 'Saving…',
};

/** What a settled card says once the decision has landed. */
const DECIDED_LABEL: Record<string, string> = {
  approved: 'approved',
  rejected: 'rejected',
  sent_back: 'sent back',
  partial: 'partial',
  pending: 'pending',
};

/** What a card says in place of its buttons while the run still owes it
 *  checks or a PR (#1058). Deciding then would be deciding unchecked work. */
const DELIVERY_LABEL: Record<ReviewDelivery, string> = {
  agent: 'Agent still working',
  checks: 'Running checks',
  pr: 'Opening PR',
};

type EditTarget = { record: StagedRecord; action: StagedAction };

export function ReviewPanel() {
  const boardId = selectedBoardId.value;
  const [editing, setEditing] = useState<EditTarget | null>(null);
  const [rejecting, setRejecting] = useState<StagedRecord | null>(null);
  const [sendingBack, setSendingBack] = useState<StagedRecord | null>(null);

  useEffect(() => {
    if (boardId) void refreshReview(boardId);
  }, [boardId]);

  const groups = reviewGroups.value;
  const focusId = reviewFocusItemId.value;
  const sectionRef = useRef<HTMLElement>(null);
  const scrolledFor = useRef<string | null>(null);

  // Arriving for one card — from a run item's outcome, a feed link or the
  // waiting badge — only helps if that card is where the eye lands (#704). The
  // highlight alone left it wherever the queue happened to put it, often below
  // the fold. Once per request: re-running on every queue refresh would drag
  // the page back to the card while someone scrolls through the rest. It also
  // re-runs when the queue arrives, for a card that was not loaded yet.
  useEffect(() => {
    if (!focusId) {
      scrolledFor.current = null;
      return;
    }
    if (scrolledFor.current === focusId || !sectionRef.current) return;
    const card = Array.from(
      sectionRef.current.querySelectorAll<HTMLElement>('[data-item-id]'),
    ).find((el) => el.getAttribute('data-item-id') === focusId);
    if (!card) return;
    scrolledFor.current = focusId;
    const reduceMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    card.scrollIntoView?.({
      block: 'center',
      behavior: reduceMotion ? 'auto' : 'smooth',
    });
    // Keyboard and screen-reader users arrive at the card too, not at the top
    // of the page with a highlight they cannot see.
    card.focus?.({ preventScroll: true });
  }, [focusId, groups]);

  if (!boardId) {
    return <p class="board-empty">Pick a source to review its items.</p>;
  }

  const open = groups.flatMap((g) => g.items).filter((r) => r.open).length;

  return (
    <section class="board-review" ref={sectionRef}>
      <header class="board-review-head">
        <h2>Review</h2>
        <p class="board-subtitle">
          {open === 0
            ? 'Nothing is waiting for you here.'
            : `${open} item${open === 1 ? '' : 's'} awaiting your decision.`}
        </p>
      </header>

      {reviewError.value && <p class="board-error">{reviewError.value}</p>}

      {groups.length === 0 && !reviewError.value && (
        <p class="board-empty">
          Nothing has been worked here yet. Start a run to have items
          picked up; in <strong>propose</strong> mode every write lands here
          first.
        </p>
      )}

      {groups.map((group) => (
        <section key={group.disposition} class="board-review-group">
          <h3 class={`board-disposition board-disposition-${group.disposition}`}>
            {dispositionLabel(group.disposition)}
            <span class="board-review-count mono">{group.count}</span>
          </h3>
          {group.items.map((record) => (
            <ReviewCard
              key={record.item_id}
              record={record}
              boardId={boardId}
              focused={reviewFocusItemId.value === record.item_id}
              onEdit={(action) => setEditing({ record, action })}
              onReject={() => setRejecting(record)}
              onSendBack={() => setSendingBack(record)}
            />
          ))}
        </section>
      ))}

      <PromptDialog
        open={editing !== null}
        title={editing ? `Edit ${editing.action.action}` : 'Edit'}
        body={
          'This replaces what the agent proposed. You still have to approve it ' +
          'afterwards — editing is not itself a decision.'
        }
        initial={
          editing
            ? String(editing.action.params.body ?? editing.action.preview ?? '')
            : ''
        }
        multiline
        confirmLabel="Save"
        onConfirm={async (value) => {
          if (!editing) return;
          const { record, action } = editing;
          setEditing(null);
          await editStaged(boardId, record.item_id, action.id, {
            ...action.params,
            body: value,
          });
        }}
        onCancel={() => setEditing(null)}
      />

      <PromptDialog
        open={rejecting !== null}
        title={
          rejecting
            ? `Reject ${rejecting.item_key || rejecting.item_id}`
            : 'Reject'
        }
        body="Nothing is posted to the source."
        placeholder="Why (the agent sees this)"
        confirmLabel="Reject"
        allowEmpty
        onConfirm={async (value) => {
          if (!rejecting) return;
          const record = rejecting;
          setRejecting(null);
          await rejectStaged(boardId, record.item_id, value);
        }}
        onCancel={() => setRejecting(null)}
      />

      {/* Send back REQUIRES a note, unlike reject. The agent is about to work
          this item again and the note is the only thing telling it what to
          change; a blank one looks like progress and is not. Refusing to act,
          by contrast, explains itself. */}
      <PromptDialog
        open={sendingBack !== null}
        title={
          sendingBack
            ? `Send back ${sendingBack.item_key || sendingBack.item_id}`
            : 'Send back'
        }
        body={
          'The agent works this again with your note. Nothing is posted to ' +
          'the source, and its staged actions are discarded.'
        }
        placeholder="What should it do differently, or what do you need to know?"
        confirmLabel="Send back"
        multiline
        onConfirm={async (value) => {
          if (!sendingBack) return;
          const record = sendingBack;
          setSendingBack(null);
          await sendBackStaged(boardId, record.item_id, value);
        }}
        onCancel={() => setSendingBack(null)}
      />

      <ResumeNotice />
    </section>
  );
}

/**
 * What actually happened to a sent-back item.
 *
 * Shown rather than assumed, because the three tiers are genuinely different
 * and only one of them keeps the agent's own reasoning. Telling a reviewer
 * their context was preserved when it was not would make them trust the next
 * answer more than it deserves.
 */
function ResumeNotice() {
  const outcome = lastResumeOutcome.value;
  if (!outcome) return null;
  return (
    <p
      class={`board-resume-notice ${outcome.dispatched ? '' : 'is-warning'}`}
      role="status"
    >
      {outcome.detail}
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        onClick={() => {
          lastResumeOutcome.value = null;
        }}
      >
        Dismiss
      </button>
    </p>
  );
}

function ReviewWorktreeRow({ wt }: { wt: ReviewWorktree }) {
  const href = `/tasks/${encodeURIComponent(wt.task_id)}/changes`;
  const summary = wt.removed
    ? 'worktree removed — branch kept'
    : wt.stat
      ? diffStatLabel(wt.stat)
      : 'changes not recorded yet';
  return (
    <div class="board-review-worktree">
      <span class="board-review-branch mono">⎇ {wt.branch}</span>
      <span class="board-review-diffstat">{summary}</span>
      <a
        class="board-review-link"
        href={routeHref(href)}
        onClick={(e) => {
          e.preventDefault();
          navigate(href);
        }}
      >
        View changes →
      </a>
    </div>
  );
}

function ReviewVerificationRow({ v }: { v: VerificationSummary }) {
  if (!v || v.state === 'none') return null;
  const ok = v.state === 'passed';
  return (
    <div
      class={`board-review-verify ${ok ? 'is-pass' : 'is-fail'}`}
      data-testid="review-verification"
    >
      <span class="board-review-verify-badge">
        {ok
          ? `Checks passed${v.first_pass ? ' (1st pass)' : ` (attempt ${v.attempt})`}`
          : v.state === 'timed_out'
            ? `Checks timed out (attempt ${v.attempt})`
            : `Checks failed (attempt ${v.attempt})`}
      </span>
      {v.results.length > 0 && (
        <span class="board-review-verify-checks mono">
          {v.results.map((r) => `${r.name}:${r.status}`).join(' · ')}
        </span>
      )}
    </div>
  );
}

/**
 * The linked pull request, read live (state, checks, review) so the reviewer
 * can decide without opening GitHub. `onPull` hands each read to the card,
 * which uses it to gate the Merge button.
 */
function ReviewPrRow({
  pr,
  onPull,
}: {
  pr: BoardPrInfo;
  onPull: (pull: Pull) => void;
}) {
  if (!pr.url) return null;
  const repo = pr.repo || repoFromPullUrl(pr.url);
  const href = safeHref(pr.url);
  return (
    <div class="board-review-pr-live" data-testid="review-pr">
      {repo && pr.number != null ? (
        <PrStatus repo={repo} number={pr.number} url={pr.url} onPull={onPull} />
      ) : href ? (
        <a
          class="board-review-link"
          href={href}
          target="_blank"
          rel="noreferrer noopener"
        >
          Open PR ↗
        </a>
      ) : (
        <span class="board-review-link">PR {pr.number != null ? `#${pr.number}` : ''}</span>
      )}
      {pr.merge_error && (
        <span class="board-review-partial">{pr.merge_error}</span>
      )}
    </div>
  );
}

/** Labels a reviewer can merge on without being asked twice. */
const MERGE_WITHOUT_ASKING = new Set(['ready', 'no_checks']);

function ReviewCard({
  record,
  boardId,
  focused,
  onEdit,
  onReject,
  onSendBack,
}: {
  record: StagedRecord;
  boardId: string;
  focused: boolean;
  onEdit: (action: StagedAction) => void;
  onReject: () => void;
  onSendBack: () => void;
}) {
  const pending = record.pending_actions ?? [];
  // The live read only informs the reviewer; the stored record decides
  // whether this approval carries `merge_pr`. The server is the one that
  // knows what to do with a PR that was merged or closed behind our back:
  // already merged → it skips the merge, posts "Fixed in" and runs
  // close-on-merge (for a record saved without `repo` or `head_sha` too: it
  // asks GitHub first); closed → it refuses and posts nothing. Dropping
  // `merge_pr` here on the live state lost both guards.
  const [live, setLive] = useState<Pull | null>(null);
  const [confirm, setConfirm] = useState<'merge' | 'closed' | null>(null);
  const hasOpenPr = Boolean(record.pr?.url && !record.pr?.merged);
  const liveMerged = live?.state === 'merged';
  // Closed without merging: there is nothing to merge, and a staged
  // "Fixed in #N" would no longer be true, so it is said and asked about.
  const liveClosed = live?.state === 'closed';
  const showMerge = hasOpenPr && !liveClosed;
  const merge = () =>
    void approveStaged(boardId, record, undefined, { mergePr: true });
  const approve = () => void approveStaged(boardId, record);
  const canApprove = pending.length > 0 || showMerge;
  // The KIND of decision in flight, not merely that one is. Approving a
  // customer-visible comment is a real call to the vendor and can take
  // seconds; a card that only greyed itself out gave no way to tell that wait
  // apart from a wedged page, so each button now names the verb it waits on.
  const inFlight = decisionPending.value[record.item_id];
  const isBusy = inFlight !== undefined;
  const evidence = Object.entries(record.evidence ?? {});
  const itemClose = (record.result?.item_close ?? null) as ItemCloseResult | null;

  return (
    <article
      class={[
        'board-review-card',
        focused ? 'is-focused' : '',
        record.open ? '' : 'is-decided',
        isBusy ? 'is-deciding' : '',
      ]
        .filter(Boolean)
        .join(' ')}
      data-item-id={record.item_id}
      aria-busy={isBusy ? 'true' : undefined}
      // Focusable only while it is the card someone was sent to, so arriving
      // can move focus here without adding every card to the tab order.
      tabIndex={focused ? -1 : undefined}
    >
      <header class="board-review-card-head">
        <span class="board-review-key mono">
          {record.item_key || record.item_id}
        </span>
        <span class="board-review-title">{record.item_title}</span>
        {/* Not optional: a reviewer will want to see the ticket natively
            before approving a customer-visible reply. */}
        {record.item_url && (
          <a
            class="board-review-link"
            href={record.item_url}
            target="_blank"
            rel="noreferrer noopener"
          >
            Open ticket ↗
          </a>
        )}
      </header>

      {/* The code behind the proposed reply (#701). A reviewer approving
          "Fixed on kc/…" should see what "fixed" was before saying yes. */}
      {record.worktree?.branch && <ReviewWorktreeRow wt={record.worktree} />}
      {record.verification && record.verification.state !== 'none' && (
        <ReviewVerificationRow v={record.verification} />
      )}
      {record.pr?.url && <ReviewPrRow pr={record.pr} onPull={setLive} />}

      {pending.length > 0 && (
        <ul class="board-review-actions">
          {pending.map((action) => (
            <li key={action.id} class="board-review-action">
              <div class="board-review-action-head">
                <span class="board-review-action-name mono">
                  {action.action}
                </span>
                {action.edited && (
                  <span class="board-review-edited">edited by you</span>
                )}
                <MutatorOnly>
                  <button
                    type="button"
                    class="btn btn-ghost btn-sm"
                    disabled={isBusy}
                    onClick={() => onEdit(action)}
                  >
                    {inFlight === 'edit' ? PENDING_LABEL.edit : 'Edit'}
                  </button>
                </MutatorOnly>
              </div>
              {/* Verbatim <pre>, never markup. This text is about to be shown
                  to a customer, so what the reviewer reads has to be exactly
                  what gets sent. */}
              <pre class="board-review-preview">
                {action.preview || JSON.stringify(action.params, null, 2)}
              </pre>
            </li>
          ))}
        </ul>
      )}

      {record.reason && (
        <p class="board-review-reason">
          <strong>Why:</strong> {record.reason}
        </p>
      )}

      {evidence.length > 0 && (
        <ul class="board-evidence-chips">
          {evidence.map(([key, value]) => (
            <li key={key} class="board-evidence-chip">
              <span class="board-evidence-key">{key.replace(/_/g, ' ')}</span>
              {/* Not String(value): evidence is arbitrary JSON, and anything
                  that was not a scalar rendered as the useless
                  `[object Object]`. */}
              <span class="mono">{evidenceValueLabel(value)}</span>
            </li>
          ))}
        </ul>
      )}

      {!record.open && (
        <p class="board-review-decided">
          <span class={`board-decided-pill board-decided-${record.state}`}>
            {DECIDED_LABEL[record.state] ?? record.state}
          </span>
          {record.decided_by ? ` · ${record.decided_by}` : ''}
          {record.state === 'partial' && (
            <span class="board-review-partial">
              {' '}
              — {itemClose?.error
                ? (itemClose.message || itemClose.error)
                : 'some writes failed; read the results before retrying'}
            </span>
          )}
          {record.state === 'approved' && itemClose && (
            itemClose.closed ? (
              <span data-testid="review-item-close"> · source issue closed</span>
            ) : (itemClose.skipped_reason === 'no_set_status'
              || itemClose.skipped_reason === 'unconfigured') ? (
              <span class="board-review-partial" data-testid="review-item-close">
                {' '}· {itemClose.message || 'source issue was not closed'}
              </span>
            ) : null
          )}
        </p>
      )}

      {record.open && record.state === 'partial' && itemClose?.error && (
        <p class="board-review-decided" data-testid="review-item-close">
          <span class="board-decided-pill board-decided-partial">partial</span>
          <span class="board-review-partial">
            {' '}— {itemClose.message || itemClose.error}
          </span>
        </p>
      )}

      {record.open && record.delivery && (
        <p class="board-review-delivery" role="status">
          <span class="board-spinner" aria-hidden="true" />
          {DELIVERY_LABEL[record.delivery] ?? 'Still being checked'}
          <span class="board-review-delivery-hint">
            — it can be decided once the run has finished with it
          </span>
        </p>
      )}

      {record.open && liveClosed && (
        <p class="board-review-partial" role="status" data-testid="review-pr-closed">
          PR #{live?.number ?? record.pr?.number} was closed without merging. Reopen it
          on GitHub to merge it, or approve the staged actions without it.
        </p>
      )}

      {record.open && !record.delivery && (
        <MutatorOnly>
          <footer class="board-review-card-foot">
            {showMerge ? (
              <button
                type="button"
                class="btn btn-primary btn-sm"
                disabled={isBusy}
                onClick={() =>
                  live?.state === 'open' && !MERGE_WITHOUT_ASKING.has(live.label)
                    ? setConfirm('merge')
                    : merge()
                }
              >
                {inFlight === 'approve' ? (
                  <>
                    <span class="board-spinner" aria-hidden="true" />
                    {PENDING_LABEL.approve}
                  </>
                ) : liveMerged ? (
                  'Approve · PR merged'
                ) : pending.length > 0 ? (
                  'Approve & Merge PR'
                ) : (
                  'Merge PR'
                )}
              </button>
            ) : null}
            {(!showMerge || pending.length > 0) && (
              <button
                type="button"
                class={showMerge ? 'btn btn-ghost btn-sm' : 'btn btn-primary btn-sm'}
                disabled={isBusy || !canApprove}
                onClick={() =>
                  liveClosed && pending.length > 0 ? setConfirm('closed') : approve()
                }
              >
                {inFlight === 'approve' ? (
                  <>
                    <span class="board-spinner" aria-hidden="true" />
                    {PENDING_LABEL.approve}
                  </>
                ) : pending.length <= 1 ? (
                  'Approve'
                ) : (
                  `Approve ${pending.length}`
                )}
              </button>
            )}
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              disabled={isBusy}
              onClick={onReject}
            >
              {inFlight === 'reject' ? PENDING_LABEL.reject : 'Reject'}
            </button>
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              disabled={isBusy}
              onClick={onSendBack}
            >
              {inFlight === 'send_back' ? PENDING_LABEL.send_back : 'Send back'}
            </button>
          </footer>
        </MutatorOnly>
      )}

      <ConfirmDialog
        open={confirm === 'merge'}
        title="Merge anyway?"
        body={live ? [live.label_text, live.note || live.summary].filter(Boolean).join('. ') : ''}
        confirmLabel="Merge"
        onConfirm={() => {
          setConfirm(null);
          merge();
        }}
        onCancel={() => setConfirm(null)}
      />
      <ConfirmDialog
        open={confirm === 'closed'}
        title="Approve without a merged PR?"
        body={`PR #${live?.number ?? record.pr?.number ?? ''} was closed without merging. The staged actions will still run, including any comment that says it fixed this.`}
        confirmLabel="Approve anyway"
        onConfirm={() => {
          setConfirm(null);
          approve();
        }}
        onCancel={() => setConfirm(null)}
      />
    </article>
  );
}
