import { useState } from 'preact/hooks';
import type { Pull, PullOrigin } from '../../api/pulls';
import { AppLink } from '../../components/AppLink';
import { PrStatus } from '../../components/PrStatus';
import { listedPull } from '../../store/pulls';

/**
 * One pull request: what it is, its live status with every check, and the
 * way back to the Build or Factory item that opened it.
 */
export function PullDetail({ repo, number }: { repo: string; number: number }) {
  // The strip does the reading and the refreshing; this page borrows what it
  // read for the title, so there is one request and one source of truth.
  const [pull, setPull] = useState<Pull | null>(null);
  const [failed, setFailed] = useState(false);
  const listed = listedPull(repo, number);
  const title = pull?.title ?? listed?.title;

  return (
    <div class="route pulls-route">
      <header class="route-header">
        <h1 class="route-title">
          <AppLink class="pulls-back" path="/pulls">
            Pull requests
          </AppLink>{' '}
          <span class="muted">/ #{number}</span>
        </h1>
        {title ? (
          <p class="pulls-detail-title">{title}</p>
        ) : (
          !failed && (
            <span
              class="kc-skel-bar pulls-title-skel"
              role="status"
              aria-busy="true"
              aria-label="Loading title"
            />
          )
        )}
        <p class="route-subtitle muted">
          {repo}
          {pull ? ` · ${pull.branch} into ${pull.base}` : ''}
        </p>
      </header>
      <PrStatus
        repo={repo}
        number={number}
        url={listed?.url}
        onPull={setPull}
        onError={() => setFailed(true)}
        defaultOpen
      />
      {listed?.origin && <OriginLink origin={listed.origin} />}
    </div>
  );
}

/** Back to where KubeCoder opened it. Nothing when that Build is gone. */
function OriginLink({ origin }: { origin: PullOrigin }) {
  const path =
    origin.kind === 'factory'
      ? `/board?board=${encodeURIComponent(origin.board_id)}&review=${encodeURIComponent(origin.item_id)}`
      : origin.task_id && `/tasks/${encodeURIComponent(origin.task_id)}`;
  if (!path) return null;
  const from = origin.kind === 'factory' ? 'Factory' : 'Build';
  return (
    <p class="pulls-origin muted">
      Opened from the {from}:{' '}
      <AppLink path={path}>{origin.title || `Open the ${from}`}</AppLink>
    </p>
  );
}
