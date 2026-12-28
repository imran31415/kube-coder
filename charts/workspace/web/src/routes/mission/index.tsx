import { useEffect, useState } from 'preact/hooks';
import {
  missionPulse,
  missionError,
  missionCards,
  missionLastFetch,
  missionFilter,
  missionKindFilter,
  filteredMissionCards,
  refreshMission,
  startMissionPolling,
  stopMissionPolling,
  type MissionKindFilter,
} from '../../store/mission';
import { needsYouCount, type MissionState } from '../../api/mission';
import { ErrorLine } from '../../components/ErrorLine';
import { GuidePanel } from '../../components/GuidePanel';
import { Icon } from '../../components/Icon';
import { Input } from '../../components/primitives/Input';
import { EmptyState } from '../../components/primitives/EmptyState';
import { MissionBoardSkeleton } from '../../components/primitives/Skeleton';
import { MissionCard } from './MissionCard';
import { MissionDrawer } from './MissionDrawer';
import './mission.css';

// Priority order: Waiting on you leads — it's the column that needs a human.
// Review sits between Running and Done because it is finished work that still
// wants something from you; Done is the genuinely closed pile.
const COLUMNS: { state: MissionState; label: string }[] = [
  { state: 'waiting', label: 'Waiting on you' },
  { state: 'running', label: 'Running' },
  { state: 'review', label: 'Waiting for review' },
  { state: 'done', label: 'Done' },
];

const KIND_CHIPS: { value: MissionKindFilter; label: string }[] = [
  { value: 'all', label: 'All kinds' },
  { value: 'build', label: 'Builds' },
  { value: 'chat', label: 'Chats' },
  { value: 'subagent', label: 'Sub-agents' },
];

/** "14m" / "2h" wait-age label for the pulse strip. */
function waitLabel(s: number): string {
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h`;
}

export function MissionRoute() {
  // Namespaced id of the card open in the detail drawer (null = closed).
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    startMissionPolling(10000);
    return () => stopMissionPolling();
  }, []);

  const pulse = missionPulse.value;
  const cards = filteredMissionCards.value;
  const hasAny = missionCards.value.length > 0;
  const filtering = missionFilter.value.trim() !== '' || missionKindFilter.value !== 'all';

  return (
    <div class="route route-mission">
      <header class="route-header">
        <h1 class="route-title">Workspace overview</h1>
        <p class="route-subtitle muted">
          Every agent across builds, chats and sub-agents — one queue.
        </p>
      </header>

      <GuidePanel
        title="How the overview works"
        storageKey="kc.guide.mission"
        intro="One board for everything the workspace is doing. Cards flow right as agents finish; the left column is where your attention pays off."
        steps={[
          {
            title: 'Waiting on you comes first',
            body: 'Agents paused on a permission menu or question land here, amber-edged. Answer with the inline quick-reply buttons — no need to open the session.',
          },
          {
            title: 'Running shows live work',
            body: 'Builds, hypervisor chats and spawned sub-agents currently executing, each with a one-line headline of what it is doing right now.',
          },
          {
            title: 'Waiting for review is work you can merge',
            body: 'A build that succeeded and left a pull request behind lands here rather than in Done — the agent has finished, you have not. The card carries its PR link.',
          },
          {
            title: 'Done is the recent history',
            body: 'Everything else that finished — completed, failed or killed — and idle chats settle in Done for the last 48 hours. Click a card for its timeline, recent output and a follow-up composer; Open jumps to the full session.',
          },
          {
            title: 'Filter to focus',
            body: 'Chips narrow by kind (builds / chats / sub-agents); the text box matches repo, branch, title or headline.',
          },
        ]}
      />

      <div class="mission-toolbar">
        <div class="mission-chips" role="group" aria-label="Filter by kind">
          {KIND_CHIPS.map((c) => (
            <button
              key={c.value}
              type="button"
              class={`mission-chip ${missionKindFilter.value === c.value ? 'mission-chip-on' : ''}`}
              aria-pressed={missionKindFilter.value === c.value}
              onClick={() => (missionKindFilter.value = c.value)}
            >
              {c.label}
            </button>
          ))}
        </div>
        <Input
          class="mission-filter"
          placeholder="Filter by repo, branch, headline…"
          value={missionFilter.value}
          onInput={(e) => (missionFilter.value = (e.target as HTMLInputElement).value)}
          aria-label="Filter cards by text"
        />
      </div>

      {pulse && (
        <div class="mission-pulse">
          <span><b>{pulse.running}</b> running</span>
          <span class={needsYouCount(pulse) > 0 ? 'mission-pulse-warn' : ''}>
            <b>{needsYouCount(pulse)}</b> waiting on you
          </span>
          {pulse.waiting > needsYouCount(pulse) && (
            <span><b>{pulse.waiting - needsYouCount(pulse)}</b> idle</span>
          )}
          {pulse.review > 0 && (
            <span><b>{pulse.review}</b> to review</span>
          )}
          <span><b>{pulse.done_today}</b> done today</span>
          {pulse.oldest_wait_s > 0 && (
            <span>oldest wait <b class="mission-pulse-warn">{waitLabel(pulse.oldest_wait_s)}</b></span>
          )}
        </div>
      )}

      {missionError.value && (
        <ErrorLine message="Couldn't load the overview." onAction={() => void refreshMission()} />
      )}

      {missionLastFetch.value === null && !hasAny && !missionError.value ? (
        <MissionBoardSkeleton />
      ) : !hasAny ? (
        // "No agents" is only true when the read worked; a failed one has
        // already said so above.
        missionError.value ? null : (
          <EmptyState
            icon={<Icon name="mission" size={24} />}
            title="No agents on the board"
            description="Start a build or a chat and it will appear here."
          />
        )
      ) : cards.length === 0 && filtering ? (
        <EmptyState title="No matches" description="Try clearing the filters." />
      ) : (
        <div class="mission-board">
          {COLUMNS.map((col) => {
            const colCards = cards.filter((c) => c.state === col.state);
            const urgent = colCards.filter((c) => c.waiting_reason !== 'idle');
            const idle = colCards.filter((c) => c.waiting_reason === 'idle');
            return (
              <section class="mission-col" key={col.state} aria-label={col.label}>
                <div class="mission-col-h">
                  <span class={`mission-col-dot mission-col-dot-${col.state}`} aria-hidden="true" />
                  {col.label} <span class="mission-col-count">{colCards.length}</span>
                </div>
                <div class="mission-col-cards">
                  {urgent.map((c) => (
                    <MissionCard key={c.id} card={c} onSelect={setSelectedId} />
                  ))}
                  {idle.length > 0 && (
                    <div class="mission-col-sub" title="No question was detected. The agent may still have asked something in plain text.">
                      Idle · no question detected <span class="mission-col-count">{idle.length}</span>
                    </div>
                  )}
                  {idle.map((c) => (
                    <MissionCard key={c.id} card={c} onSelect={setSelectedId} />
                  ))}
                  {colCards.length === 0 && <div class="mission-col-empty muted">Empty</div>}
                </div>
              </section>
            );
          })}
        </div>
      )}

      <MissionDrawer cardId={selectedId} onClose={() => setSelectedId(null)} />
    </div>
  );
}
