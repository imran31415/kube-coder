/**
 * Lightweight, layout-matched loading skeletons for the Web dashboard.
 *
 * Replaces empty-state flashes and bare "Loading…" text with geometry-matched
 * placeholders so headers, sidebars, and composers never jump when initial
 * data arrives. Pure CSS opacity pulse (GPU-composited) respecting
 * `prefers-reduced-motion`.
 */
import './Skeleton.css';

export function ChatSkeleton({ label = 'Loading conversation…' }: { label?: string }) {
  return (
    <div class="kc-skel-chat" role="status" aria-busy="true" aria-label={label}>
      <div class="kc-skel-chat-user" aria-hidden="true">
        <div class="kc-skel-bubble">
          <span class="kc-skel-bar" style={{ width: '72%' }} />
          <span class="kc-skel-bar" style={{ width: '48%' }} />
        </div>
      </div>
      <div class="kc-skel-chat-turn" aria-hidden="true">
        <span class="kc-skel-avatar" />
        <div class="kc-skel-turn-body">
          <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '28%' }} />
          <span class="kc-skel-bar" style={{ width: '92%' }} />
          <span class="kc-skel-bar" style={{ width: '84%' }} />
          <span class="kc-skel-bar" style={{ width: '56%' }} />
        </div>
      </div>
      <div class="kc-skel-chat-user kc-skel-delay-2" aria-hidden="true">
        <div class="kc-skel-bubble kc-skel-bubble-short">
          <span class="kc-skel-bar" style={{ width: '80%' }} />
        </div>
      </div>
      <div class="kc-skel-chat-turn kc-skel-delay-3" aria-hidden="true">
        <span class="kc-skel-avatar" />
        <div class="kc-skel-turn-body">
          <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '24%' }} />
          <span class="kc-skel-bar" style={{ width: '88%' }} />
          <span class="kc-skel-bar" style={{ width: '64%' }} />
        </div>
      </div>
    </div>
  );
}

export function ThreadListSkeleton({
  count = 5,
  label = 'Loading chats…',
}: {
  count?: number;
  label?: string;
}) {
  const widths = ['74%', '58%', '82%', '64%', '70%', '52%'];
  return (
    <div class="kc-skel-threads" role="status" aria-busy="true" aria-label={label}>
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} class={`kc-skel-thread kc-skel-delay-${i % 4}`} aria-hidden="true">
          <span class="kc-skel-dot" />
          <div class="kc-skel-thread-body">
            <span class="kc-skel-bar" style={{ width: widths[i % widths.length] }} />
            <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '36%' }} />
          </div>
        </div>
      ))}
    </div>
  );
}

export function MissionBoardSkeleton({ label = 'Loading mission board…' }: { label?: string }) {
  return (
    <div class="kc-skel-mission" role="status" aria-busy="true" aria-label={label}>
      {[0, 1, 2, 3].map((col) => (
        <div key={col} class="kc-skel-mission-col" aria-hidden="true">
          <div class="kc-skel-mission-head">
            <span class="kc-skel-dot" />
            <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '48%' }} />
          </div>
          {[0, 1].map((row) => (
            <div key={row} class={`kc-skel-card kc-skel-delay-${(col + row) % 4}`}>
              <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '42%' }} />
              <span class="kc-skel-bar" style={{ width: '86%' }} />
              <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '64%' }} />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function CardListSkeleton({
  count = 4,
  compact = false,
  label = 'Loading…',
}: {
  count?: number;
  compact?: boolean;
  label?: string;
}) {
  const widths = ['72%', '60%', '84%', '66%', '76%'];
  return (
    <div
      class={`kc-skel-cards ${compact ? 'kc-skel-cards-compact' : ''}`}
      role="status"
      aria-busy="true"
      aria-label={label}
    >
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} class={`kc-skel-card kc-skel-delay-${i % 4}`} aria-hidden="true">
          <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '32%' }} />
          <span class="kc-skel-bar" style={{ width: widths[i % widths.length] }} />
          {!compact && <span class="kc-skel-bar kc-skel-bar-meta" style={{ width: '86%' }} />}
        </div>
      ))}
    </div>
  );
}
