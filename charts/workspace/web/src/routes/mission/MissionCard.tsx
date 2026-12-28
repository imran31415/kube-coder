import { useState } from 'preact/hooks';
import type { MissionCard as Card, MissionPromptOption, PrivilegedOp } from '../../api/mission';
import { WAITING_REASON_LABEL, type BuildOverlaps, type EntropyAudit } from '../../api/tasks';
import { stopThread } from '../../api/hypervisor';
import { killTask, sendFollowup } from '../../store/tasks';
import { refreshMission } from '../../store/mission';
import { navigate } from '../../store/router';
import { sourcePath } from '../../store/factoryView';
import { serverMode } from '../../store/server-mode';
import { pushToast } from '../../store/ui';
import { MutatorOnly } from '../../components/MutatorOnly';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { useContinue } from '../tasks/useContinue';

/** A card has no room for an inline error line, so Continue toasts it. */
const toastError = (message: string) => pushToast(message, { kind: 'danger' });

const KIND_LABEL: Record<Card['kind'], string> = {
  build: 'BUILD',
  chat: 'CHAT',
  subagent: 'SUB-AGENT',
};

/** Short duration label like "42s" / "14m" / "2h" / "3d". */
export function rel(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

/** State-appropriate age: elapsed for running, wait time for waiting,
 *  "ago" for finished cards. '' when the source timestamp is missing. */
function timeLabel(card: Card): string {
  const now = Date.now() / 1000;
  if (card.state === 'running') {
    // U+FE0E forces text presentation so the glyphs never render as emoji.
    return card.created_at ? `▶︎ ${rel(now - card.created_at)}` : '';
  }
  if (card.state === 'waiting') {
    const since = card.waiting_since ?? card.updated_at;
    if (!since) return '';
    return `${rel(now - since)} ${card.waiting_reason === 'idle' ? 'idle' : 'waiting'}`;
  }
  const at = card.finished_at ?? card.updated_at;
  return at ? `${rel(now - at)} ago` : '';
}

/** Why a waiting card is parked. Renders nothing without a reason. */
function ReasonChip({ reason }: { reason: Card['waiting_reason'] }) {
  if (!reason) return null;
  const idle = reason === 'idle';
  return (
    <span
      class={`mission-reason ${idle ? '' : 'mission-reason-needs'}`}
      title={idle ? 'The turn ended and no question was detected.' : undefined}
    >
      {WAITING_REASON_LABEL[reason]}
    </span>
  );
}

/** Route for a card (or a lineage reference by namespaced id).
 *
 *  A CTO chat used to route to the /cto page rather than to the thread (#467),
 *  because Chat's list excluded CTO threads so the thread URL had nothing to
 *  open. With one list (#683) every chat card opens its own chat, which is what
 *  a card pointing at a conversation always meant. */
export function cardHref(id: string): string {
  const [kind, ref] = id.split(/:(.*)/s);
  if (kind === 'chat') return `/hypervisor/${ref}`;
  return `/tasks/${ref}`;
}

/** Evidence chip row on a Done card (and in the drawer): test tallies and
 *  tsc results as ✓/✕ pills, PR links as neutral pills. Renders nothing when
 *  the card carries no evidence. */
export function EvidenceChips({ evidence }: { evidence: Card['evidence'] }) {
  if (evidence.length === 0) return null;
  return (
    <div class="mission-evidence">
      {evidence.map((ev) =>
        ev.link ? (
          <a
            key={ev.label}
            class="mission-chip mission-chip-link"
            href={ev.link}
            target="_blank"
            rel="noreferrer"
            onClick={(e) => e.stopPropagation()}
          >
            {ev.label} ↗
          </a>
        ) : (
          <span
            key={ev.label}
            class={`mission-chip ${ev.ok ? 'mission-chip-ok' : 'mission-chip-bad'}`}
          >
            {ev.ok ? '✓' : '✕'} {ev.label}
          </span>
        ),
      )}
    </div>
  );
}

/** Privileged-ops audit badge & list (#950): surfaces high-risk operations
 *  detected in a Build's transcript so skip-permissions Builds can be audited
 *  at a glance. Renders nothing when no privileged ops were recorded. */
export function PrivilegedOpsSummary({
  ops,
  autoApprove,
  maxItems = 3,
}: {
  ops?: PrivilegedOp[];
  autoApprove?: boolean;
  maxItems?: number;
}) {
  if (!ops || ops.length === 0) return null;
  const shown = maxItems > 0 ? ops.slice(0, maxItems) : ops;
  const hidden = ops.length - shown.length;
  return (
    <div class="mission-priv" onClick={(e) => e.stopPropagation()}>
      <div class="mission-priv-head">
        <span class="mission-priv-badge">
          ⚠ {ops.length} privileged {ops.length === 1 ? 'op' : 'ops'}
        </span>
        {autoApprove && <span class="mission-priv-auto">auto-approve</span>}
      </div>
      <ul class="mission-priv-list">
        {shown.map((op, i) => (
          <li key={op.id || i} class="mission-priv-item">
            <span class="mission-priv-rule">{op.label}</span>
            {op.summary && <span class="mission-priv-cmd">{op.summary}</span>}
          </li>
        ))}
        {hidden > 0 && <li class="mission-priv-more">+{hidden} more</li>}
      </ul>
    </div>
  );
}

/** Short file-list preview like "server.py, worktrees.py +2" with full paths in tooltip. */
function formatOverlapFiles(files: string[], maxShown = 2): string {
  const short = files.slice(0, maxShown).map((p) => p.split('/').pop() || p);
  const extra = files.length - short.length;
  return extra > 0 ? `${short.join(', ')} +${extra}` : short.join(', ');
}

/** Parallel isolated Build file-overlap & predicted merge-conflict badges (#945). */
export function OverlapBadges({ overlaps }: { overlaps?: BuildOverlaps | null }) {
  if (!overlaps || !overlaps.peers || overlaps.peers.length === 0) return null;
  return (
    <div
      class={`mission-overlap ${overlaps.has_conflict ? 'mission-overlap-conflict' : ''}`}
      onClick={(e) => e.stopPropagation()}
    >
      {overlaps.peers.map((peer) => {
        const shownFiles = peer.conflict && peer.conflicting_files.length > 0
          ? peer.conflicting_files
          : peer.files;
        const label = peer.conflict ? 'will conflict with' : 'also edited by';
        return (
          <button
            key={peer.task_id}
            type="button"
            class={`mission-overlap-row ${peer.conflict ? 'mission-overlap-row-conflict' : 'mission-overlap-row-warn'}`}
            title={`${label} ${peer.title}${peer.branch ? ` (${peer.branch})` : ''}: ${shownFiles.join(', ')}`}
            onClick={() => navigate(`/tasks/${peer.task_id}/changes`)}
          >
            <span class="mission-overlap-kind">{peer.conflict ? '⚠ will conflict with' : 'also edited by'}</span>{' '}
            <span class="mission-overlap-peer">{peer.title}</span>
            {shownFiles.length > 0 && (
              <>
                : <span class="mission-overlap-files">{formatOverlapFiles(shownFiles)}</span>
              </>
            )}
          </button>
        );
      })}
    </div>
  );
}

/** Entropy audit badge on a Build card (#953): surfaces severity-2+ findings at a glance. */
export function EntropyAuditBadge({ audit }: { audit?: EntropyAudit | null }) {
  if (!audit || audit.max_severity < 2 || !audit.findings?.length) return null;
  const high = audit.findings.filter((f) => f.severity >= 2);
  if (high.length === 0) return null;
  const cats = Array.from(new Set(high.map((f) => f.category.replaceAll('_', ' '))));
  const danger = audit.test_weakening && !audit.acknowledged;
  return (
    <div
      class={`mission-audit ${danger ? 'mission-audit-danger' : 'mission-audit-warn'}`}
      title={high.map((f) => `[sev ${f.severity}] ${f.summary}`).join('\n')}
    >
      <span class="mission-audit-label">
        {danger
          ? '⚠ test weakening'
          : audit.test_weakening
            ? 'test weakening (ack)'
            : `⚠ audit: ${cats.join(', ')}`}
      </span>
      <span class="mission-audit-count">{high.length}</span>
    </div>
  );
}

function outcomeTone(outcome: NonNullable<Card['outcome']>): { cls: string; glyph: string } {
  if (outcome.label === 'unverified_success') {
    return { cls: 'mission-outcome-warn', glyph: '○' };
  }
  if (outcome.ok) {
    return { cls: 'mission-outcome-ok', glyph: '✓' };
  }
  return { cls: 'mission-outcome-bad', glyph: '✕' };
}

/** Stands in for the BUILD label on a Build the Factory started, and opens
 *  the source it works. Without it the same agent reads as two pieces of
 *  work on the page's two views. One label, because the row has room for one. */
function FactoryChip({ boardId }: { boardId: string }) {
  return (
    <button
      type="button"
      class="mission-kind mission-factory-chip"
      title="Started by the Factory. Open its source."
      onClick={(e) => {
        e.stopPropagation();
        navigate(sourcePath(boardId));
      }}
    >
      FACTORY
    </button>
  );
}

/** What a card is: a Build, a chat, a sub-agent, or work the Factory started.
 *  The card and the drawer it opens share it, so the two always agree. */
export function KindLabel({ card }: { card: Card }) {
  // With the Factory off there is no source to open, so it is a plain Build.
  const sourceId = serverMode.value.boardEnabled === false ? undefined : card.board?.id;
  if (sourceId) return <FactoryChip boardId={sourceId} />;
  const isCto = card.persona === 'cto';
  return (
    <span class={`mission-kind ${isCto ? 'mission-kind-cto' : ''}`}>
      {isCto ? 'AI CTO' : KIND_LABEL[card.kind]}
    </span>
  );
}

/**
 * One board card. The whole body is clickable — it opens the detail drawer
 * when the board provides onSelect (falling back to full-session navigation),
 * while the Open footer button always navigates. Footer buttons and
 * quick-replies stop propagation so actions never double as selection.
 */
export function MissionCard({
  card,
  onSelect,
}: {
  card: Card;
  onSelect?: (id: string) => void;
}) {
  const [confirmKill, setConfirmKill] = useState(false);
  const [busy, setBusy] = useState(false);
  const cont = useContinue(toastError);

  const live = card.state === 'running' || card.state === 'waiting';
  const isTask = card.kind !== 'chat';
  const idle = card.waiting_reason === 'idle';
  const needsYou = card.state === 'waiting' && !idle;
  const open = () => navigate(cardHref(card.id));
  const select = onSelect ? () => onSelect(card.id) : open;

  async function onKill() {
    setConfirmKill(false);
    setBusy(true);
    try {
      // killTask (store) already toasts + refreshes the Build list.
      await killTask(card.ref_id);
      await refreshMission();
    } finally {
      setBusy(false);
    }
  }

  async function onStopChat() {
    setBusy(true);
    try {
      await stopThread(card.ref_id);
      pushToast('Stop requested', { kind: 'warn' });
      await refreshMission();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Stop failed', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  // Same wire format as MessageChat's quick replies: send the option's key
  // ("2", "y", …) as a follow-up so tmux forwards the keystroke to the TUI.
  async function onChoose(opt: MissionPromptOption) {
    setBusy(true);
    try {
      await sendFollowup(card.ref_id, String(opt.index));
      await refreshMission();
    } finally {
      setBusy(false);
    }
  }

  return (
    <article
      class={`mission-card mission-card-${card.state} ${needsYou ? 'mission-card-attn' : ''} ${idle ? 'mission-card-idle' : ''}`}
      onClick={select}
      data-card-id={card.id}
    >
      <div class="mission-card-row">
        <KindLabel card={card} />
        {(card.assistant || card.model) && (
          <span class="mission-agent">
            {card.assistant}
            {card.assistant && card.model ? ' · ' : ''}
            {card.model}
          </span>
        )}
        <ReasonChip reason={card.waiting_reason} />
        <span class={`mission-time ${needsYou ? 'mission-time-warn' : ''}`}>
          {timeLabel(card)}
        </span>
      </div>

      {card.outcome && (() => {
        const tone = outcomeTone(card.outcome);
        return (
          <div class={`mission-outcome ${tone.cls}`}>
            {tone.glyph} {card.outcome.detail}
          </div>
        );
      })()}

      <EvidenceChips evidence={card.evidence} />
      <PrivilegedOpsSummary ops={card.privileged_ops} autoApprove={card.auto_approve} />
      <EntropyAuditBadge audit={card.entropy_audit} />
      <OverlapBadges overlaps={card.overlaps} />

      <div class="mission-card-title">{card.title}</div>
      {card.headline && <div class="mission-card-headline muted">{card.headline}</div>}

      {(card.repo || card.branch || (card.interventions_count ?? 0) > 0) && (
        <div class="mission-card-meta">
          {card.repo && <span>{card.repo}</span>}
          {card.branch && <span class="mission-branch">⎇ {card.branch}</span>}
          {(card.interventions_count ?? 0) > 0 && (
            <span class="mission-int-chip">
              {card.interventions_count}{' '}
              {card.interventions_count === 1 ? 'intervention' : 'interventions'}
            </span>
          )}
        </div>
      )}

      {card.children.length > 0 && (
        <div class="mission-lineage">
          └ {card.children.length} sub-agent{card.children.length === 1 ? '' : 's'}:{' '}
          {card.children.map((child, i) => (
            <span key={child.id}>
              {i > 0 && ' · '}
              <button
                type="button"
                class="mission-lineage-link"
                onClick={(e) => {
                  e.stopPropagation();
                  navigate(cardHref(child.id));
                }}
              >
                {child.title}
              </button>
            </span>
          ))}
        </div>
      )}
      {card.parent_id && (
        <div class="mission-lineage">
          ↳ spawned by{' '}
          <button
            type="button"
            class="mission-lineage-link"
            onClick={(e) => {
              e.stopPropagation();
              navigate(cardHref(card.parent_id as string));
            }}
          >
            {card.parent_id.split(/:(.*)/s)[1]}
          </button>
        </div>
      )}
      {card.continued_from && (
        <div class="mission-lineage">
          ↳{' '}
          <button
            type="button"
            class="mission-lineage-link"
            onClick={(e) => {
              e.stopPropagation();
              navigate(`/tasks/${encodeURIComponent(card.continued_from as string)}`);
            }}
          >
            continues an interrupted build
          </button>
        </div>
      )}

      {card.state === 'waiting' && card.waiting_prompt && (
        <div class="mission-prompt" onClick={(e) => e.stopPropagation()}>
          <div class="mission-prompt-label">needs your input</div>
          {card.waiting_prompt.question && (
            <div class="mission-prompt-q">{card.waiting_prompt.question}</div>
          )}
          <MutatorOnly>
            <div class="mission-prompt-replies">
              {card.waiting_prompt.options.map((o) => (
                <button
                  key={String(o.index)}
                  type="button"
                  class="mission-reply"
                  disabled={busy}
                  onClick={() => void onChoose(o)}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </MutatorOnly>
        </div>
      )}

      <div class="mission-card-foot" onClick={(e) => e.stopPropagation()}>
        {card.has_worktree && <button type="button" class="mission-foot-btn" onClick={() => navigate(`/tasks/${card.ref_id}/changes`)}>Review changes</button>}
        <button type="button" class="mission-foot-btn mission-foot-primary" onClick={open}>
          Open
        </button>
        <div class="mission-foot-right">
          {card.can_continue && (
            <MutatorOnly>
              <button
                type="button"
                class="mission-foot-btn mission-foot-primary"
                disabled={cont.isBusy(card.ref_id)}
                onClick={() => void cont.run(card.ref_id)}
              >
                {cont.isBusy(card.ref_id) ? 'Continuing…' : 'Continue'}
              </button>
            </MutatorOnly>
          )}
          {live && isTask && (
            <MutatorOnly>
              <button
                type="button"
                class="mission-foot-btn mission-foot-danger"
                disabled={busy}
                onClick={() => setConfirmKill(true)}
              >
                Kill
              </button>
            </MutatorOnly>
          )}
          {card.kind === 'chat' && card.state === 'running' && (
            <MutatorOnly>
              <button
                type="button"
                class="mission-foot-btn mission-foot-danger"
                disabled={busy}
                onClick={() => void onStopChat()}
              >
                Stop
              </button>
            </MutatorOnly>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={confirmKill}
        title="Kill this agent?"
        body={`"${card.title}" will be terminated. This cannot be undone.`}
        confirmLabel="Kill"
        destructive
        onConfirm={() => void onKill()}
        onCancel={() => setConfirmKill(false)}
      />
    </article>
  );
}
