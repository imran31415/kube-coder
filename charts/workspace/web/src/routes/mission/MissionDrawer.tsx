import { useEffect, useState } from 'preact/hooks';
import {
  getMissionCardDetail,
  type MissionDetail,
  type MissionTimelineEntry,
} from '../../api/mission';
import { sendThreadMessage } from '../../api/hypervisor';
import { sendFollowup } from '../../store/tasks';
import { refreshMission } from '../../store/mission';
import { navigate } from '../../store/router';
import { pushToast } from '../../store/ui';
import { Drawer } from '../../components/Drawer';
import { Button } from '../../components/primitives/Button';
import { MutatorOnly } from '../../components/MutatorOnly';
import { rel, cardHref, EvidenceChips, PrivilegedOpsSummary } from './MissionCard';
import { fmtDuration } from '../hypervisor/activity';

// Live cards keep moving while the drawer is open — refresh on this cadence.
const DETAIL_REFRESH_MS = 8000;

/** Dot tone for a timeline entry, keyed off the server's status field. */
function entryTone(e: MissionTimelineEntry): string {
  if (e.status === 'error') return 'error';
  if (e.status === 'pending') return 'pending';
  if (e.status === 'muted' || e.kind === 'status') return 'muted';
  return 'ok';
}

/**
 * Detail drawer for one board card (#425 phase 3): activity timeline,
 * bounded output tail, and a follow-up composer so any agent can be steered
 * without leaving the board. Selecting a card opens it; Escape/scrim closes.
 */
export function MissionDrawer({
  cardId,
  onClose,
}: {
  cardId: string | null;
  onClose: () => void;
}) {
  const [detail, setDetail] = useState<MissionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [sending, setSending] = useState(false);

  useEffect(() => {
    setDetail(null);
    setError(null);
    setMessage('');
    if (!cardId) return;
    let alive = true;
    const load = async () => {
      try {
        const d = await getMissionCardDetail(cardId);
        if (!alive) return;
        setDetail(d);
        setError(null);
      } catch (err) {
        if (alive) setError(err instanceof Error ? err.message : String(err));
      }
    };
    void load();
    const timer = setInterval(() => void load(), DETAIL_REFRESH_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [cardId]);

  const card = detail?.card ?? null;
  const live = card != null && (card.state === 'running' || card.state === 'waiting');
  // Follow-ups reach a task's tmux session only while it's alive; idle chats
  // stay messageable — sending resumes the thread.
  const canCompose = card != null && (card.kind === 'chat' || live);
  const now = Date.now() / 1000;

  async function onSend() {
    const text = message.trim();
    if (!card || !text || sending) return;
    setSending(true);
    try {
      if (card.kind === 'chat') {
        await sendThreadMessage(card.ref_id, text);
        pushToast('Message sent', { kind: 'success' });
      } else {
        // sendFollowup (store) already toasts success/failure.
        await sendFollowup(card.ref_id, text);
      }
      setMessage('');
      await refreshMission();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Send failed', { kind: 'danger' });
    } finally {
      setSending(false);
    }
  }

  return (
    <Drawer open={cardId != null} onClose={onClose} title={card?.title ?? 'Agent detail'}>
      {error && <div class="mission-error" role="alert">{error}</div>}
      {!error && !detail && <div class="muted">Loading…</div>}

      {card && detail && (
        <div class="mission-drawer">
          <div class="mission-drawer-meta">
            <span class="mission-kind">{card.kind.toUpperCase()}</span>
            <span class={`mission-drawer-state mission-drawer-state-${card.state}`}>
              {card.state}
            </span>
            {(card.assistant || card.model) && (
              <span class="mission-agent">
                {card.assistant}
                {card.assistant && card.model ? ' · ' : ''}
                {card.model}
              </span>
            )}
          </div>
          {card.headline && <p class="mission-drawer-headline muted">{card.headline}</p>}
          {card.outcome && (
            <div class={`mission-drawer-outcome ${
              card.outcome.label === 'unverified_success'
                ? 'mission-outcome-warn'
                : card.outcome.ok
                  ? 'mission-outcome-ok'
                  : 'mission-outcome-bad'
            }`}>
              <span>
                {card.outcome.label === 'unverified_success' ? '○' : card.outcome.ok ? '✓' : '✕'}{' '}
                {card.outcome.detail}
              </span>
              {card.outcome.attribution && (
                <div class="mission-outcome-attr muted">{card.outcome.attribution}</div>
              )}
              {card.outcome.reasons && card.outcome.reasons.length > 0 && !card.outcome.attribution && (
                <div class="mission-outcome-attr muted">{card.outcome.reasons.join(' · ')}</div>
              )}
            </div>
          )}
          <EvidenceChips evidence={card.evidence} />
          <PrivilegedOpsSummary ops={card.privileged_ops} autoApprove={card.auto_approve} maxItems={0} />
          {(card.repo || card.branch) && (
            <div class="mission-card-meta">
              {card.repo && <span>{card.repo}</span>}
              {card.branch && <span class="mission-branch">⎇ {card.branch}</span>}
            </div>
          )}

          <div class="mission-drawer-h-row">
            <h3 class="mission-drawer-h">Timeline</h3>
            {card.trace?.coverage === 'measured' && card.trace.tool_calls > 0 && (
              <span class="mission-trace-summary">
                {card.trace.tool_calls} {card.trace.tool_calls === 1 ? 'tool' : 'tools'}
                {card.trace.edits > 0 && ` · ${card.trace.edits} ${card.trace.edits === 1 ? 'edit' : 'edits'}`}
                {card.trace.runs > 0 && ` · ${card.trace.runs} ${card.trace.runs === 1 ? 'run' : 'runs'}`}
                {card.trace.tool_errors > 0 && (
                  <span class="mission-trace-err">
                    {' · '}
                    {card.trace.tool_errors} {card.trace.tool_errors === 1 ? 'error' : 'errors'}
                  </span>
                )}
                {card.trace.truncated && ' · truncated'}
              </span>
            )}
          </div>
          {card.trace?.coverage === 'none' && (
            <div class="mission-trace-none muted">
              No tool trace ({card.assistant || 'assistant'} is not instrumented)
            </div>
          )}
          <ol class="mission-timeline">
            {detail.timeline.map((e, i) => (
              <li key={i} class="mission-timeline-row">
                <span
                  class={`mission-timeline-dot mission-timeline-dot-${entryTone(e)}`}
                  aria-hidden="true"
                />
                <div class="mission-timeline-body">
                  <div class="mission-timeline-text">
                    {e.link ? (
                      <button
                        type="button"
                        class="mission-lineage-link"
                        onClick={() => navigate(cardHref(e.link as string))}
                      >
                        {e.text}
                      </button>
                    ) : (
                      e.text
                    )}
                    {e.duration_ms != null && (
                      <span class="mission-timeline-dur">{fmtDuration(e.duration_ms)}</span>
                    )}
                    {e.exit_code != null && e.status === 'error' && (
                      <span class="mission-timeline-badge mission-timeline-badge-err">
                        exit {e.exit_code}
                      </span>
                    )}
                    {e.interrupted && (
                      <span class="mission-timeline-badge mission-timeline-badge-warn">
                        interrupted
                      </span>
                    )}
                    {e.privileged && (
                      <span class="mission-timeline-badge mission-timeline-badge-warn">
                        ⚠ {e.privileged.label}
                      </span>
                    )}
                    {e.at != null && (
                      <span class="mission-timeline-at muted">{rel(now - e.at)} ago</span>
                    )}
                  </div>
                  {e.detail && <div class="mission-timeline-detail muted">{e.detail}</div>}
                  {e.error && <div class="mission-timeline-err">{e.error}</div>}
                </div>
              </li>
            ))}
          </ol>

          {detail.output_tail && (
            <>
              <h3 class="mission-drawer-h">Recent output</h3>
              <pre class="mission-tail">{detail.output_tail}</pre>
            </>
          )}

          {canCompose && (
            <MutatorOnly>
              <div class="mission-composer">
                <textarea
                  class="mission-composer-input"
                  rows={2}
                  placeholder={
                    card.kind === 'chat' ? 'Send a message…' : 'Send a follow-up…'
                  }
                  value={message}
                  disabled={sending}
                  aria-label="Follow-up message"
                  onInput={(e) => setMessage((e.target as HTMLTextAreaElement).value)}
                />
                <Button
                  size="sm"
                  variant="primary"
                  disabled={sending || !message.trim()}
                  onClick={() => void onSend()}
                >
                  Send
                </Button>
              </div>
            </MutatorOnly>
          )}

          <div class="mission-drawer-foot">
            {card.has_worktree && <Button size="sm" onClick={() => navigate(`/tasks/${card.ref_id}/changes`)}>Review changes</Button>}
            <Button size="sm" onClick={() => navigate(cardHref(card.id))}>
              Open full session
            </Button>
          </div>
        </div>
      )}
    </Drawer>
  );
}
