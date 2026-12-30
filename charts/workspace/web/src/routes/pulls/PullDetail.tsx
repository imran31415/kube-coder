import { useState } from 'preact/hooks';
import type { Pull, PullError, PullOrigin } from '../../api/pulls';
import { agoLabel } from '../../api/scans';
import { AppLink } from '../../components/AppLink';
import { Icon } from '../../components/Icon';
import { PrStatus } from '../../components/PrStatus';
import { listedPull } from '../../store/pulls';
import { ChangesTab } from './ChangesTab';
import { DescriptionTab } from './DescriptionTab';
import { FixWithAgent } from './FixWithAgent';
import { PullActions } from './PullActions';
import { PullTitle } from './PullText';

const TABS = [
  { id: 'description', label: 'Description' },
  { id: 'changes', label: 'Changes' },
] as const;
type TabId = (typeof TABS)[number]['id'];

/**
 * One pull request: what it is, its live status with every check, what it
 * says and what it changes, and the way back to the Build or Factory item
 * that opened it.
 */
export function PullDetail({ repo, number }: { repo: string; number: number }) {
  // The strip does the reading and the refreshing; this page borrows what it
  // read for the title, so there is one request and one source of truth.
  const [pull, setPull] = useState<Pull | null>(null);
  const [failed, setFailed] = useState<PullError | null>(null);
  const [tab, setTab] = useState<TabId>('description');
  // Counts the changes made from this page: each one reads the status again.
  const [changes, setChanges] = useState(0);
  const listed = listedPull(repo, number);
  const title = pull?.title ?? listed?.title;
  // Nothing to describe and nothing changed: the status line says it all.
  const gone = !pull && failed?.code === 'not_found';
  const about = [repo];
  if (pull) {
    about.push(`${pull.branch} into ${pull.base}`);
    if (pull.updated_at) about.push(`updated ${agoLabel(Date.parse(pull.updated_at) / 1000)}`);
  }

  return (
    <div class="route pulls-route">
      <header class="route-header">
        <AppLink class="pulls-back" path="/pulls">
          <Icon name="chevron-left" size={14} /> Pull requests
        </AppLink>
        <h1 class="route-title pulls-title">
          {title ? (
            <PullTitle text={title} />
          ) : failed ? (
            'Pull request'
          ) : (
            <span
              class="kc-skel-bar pulls-title-skel"
              role="status"
              aria-busy="true"
              aria-label="Loading title"
            />
          )}{' '}
          <span class="pulls-title-number">#{number}</span>
        </h1>
        <p class="route-subtitle muted">{about.join(' · ')}</p>
      </header>
      <PrStatus
        repo={repo}
        number={number}
        url={listed?.url}
        onPull={setPull}
        onError={setFailed}
        reloadKey={changes}
        numbered={false}
        defaultOpen
      />
      {pull?.state === 'open' && (
        <div class="pulls-actions">
          {pull.checks.failed > 0 && <FixWithAgent repo={repo} number={number} />}
          <PullActions pull={pull} onChanged={() => setChanges((n) => n + 1)} />
        </div>
      )}
      {listed?.origin && <OriginLink origin={listed.origin} />}

      {!gone && (
        <>
          <div class="pulls-tabs" role="tablist" aria-label="Pull request">
            {TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                id={`pulls-tab-${t.id}`}
                aria-selected={tab === t.id}
                aria-controls="pulls-tabpanel"
                class={`pulls-tab ${tab === t.id ? 'pulls-tab-on' : ''}`}
                onClick={() => setTab(t.id)}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div
            class="pulls-tabpanel"
            id="pulls-tabpanel"
            role="tabpanel"
            aria-labelledby={`pulls-tab-${tab}`}
          >
            {tab === 'description' ? (
              <DescriptionTab repo={repo} number={number} />
            ) : (
              <ChangesTab repo={repo} number={number} />
            )}
          </div>
        </>
      )}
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
