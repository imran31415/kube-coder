import { useState } from 'preact/hooks';
import {
  LABEL_TONE,
  type ListedPull,
  type PullError,
  type PullGroup,
  type PullScope,
} from '../../api/pulls';
import { AppLink } from '../../components/AppLink';
import { PullErrorLine, SETTINGS_GITHUB } from '../../components/PrStatus';
import { Button } from '../../components/primitives/Button';
import { EmptyState } from '../../components/primitives/EmptyState';
import { Pill } from '../../components/primitives/Pill';
import { CardListSkeleton } from '../../components/primitives/Skeleton';
import { usePoll } from '../../hooks/usePoll';
import {
  loadPulls,
  pullList,
  pullListError,
  pullRepo,
  pullScope,
  setPullScope,
} from '../../store/pulls';
import { currentPath, pathSuffix, routeHref } from '../../store/router';
import { PullDetail } from './PullDetail';
import { PullTitle } from './PullText';
import './pulls.css';

/**
 * Pull requests: every open one and whether its checks passed, so nobody has
 * to open GitHub to find out.
 *
 * `/pulls` is the list, grouped by what it needs from you. `/pulls/<owner>/
 * <repo>/<number>` is one pull request. The server does the labelling and
 * the grouping; this page only shows what it is given.
 */

const POLL_MS = 30_000;
/** Rows a group shows before "Show more". */
const GROUP_LIMIT = 8;

const SCOPES: { value: PullScope; label: string }[] = [
  { value: 'ours', label: 'Opened here' },
  { value: 'all', label: 'All open' },
];

const EMPTY_HINT: Record<PullScope, string> = {
  ours: 'A pull request opened from a Build or the Factory shows up here.',
  all: 'Nothing is open in the repositories this workspace works on.',
};

const ORIGIN_NAME = { build: 'Build', factory: 'Factory' } as const;

/** `owner/repo/number` → the pull request it names, or null for the list. */
function pullTarget(suffix: string): { repo: string; number: number } | null {
  const m = /^([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/([1-9]\d{0,8})$/.exec(suffix);
  return m ? { repo: m[1], number: Number(m[2]) } : null;
}

export function PullsRoute() {
  const target = pullTarget(pathSuffix(currentPath.value));
  return target ? <PullDetail {...target} /> : <PullListPage />;
}

function PullListPage() {
  usePoll(() => loadPulls(), POLL_MS);
  const scope = pullScope.value;

  return (
    <div class="route pulls-route">
      <header class="route-header route-header-with-action">
        <div>
          <h1 class="route-title">Pull requests</h1>
          <p class="route-subtitle muted">
            Open pull requests and their checks, without leaving KubeCoder.
          </p>
        </div>
        <div class="pulls-filters">
          <RepoFilter />
          <div class="pulls-scope" role="group" aria-label="Which pull requests">
            {SCOPES.map((s) => (
              <button
                key={s.value}
                type="button"
                class={`pulls-scope-btn ${scope === s.value ? 'pulls-scope-on' : ''}`}
                aria-pressed={scope === s.value}
                onClick={() => setPullScope(s.value)}
              >
                {s.label}
              </button>
            ))}
          </div>
        </div>
      </header>
      <PullListBody />
    </div>
  );
}

/** The chosen repository, or '' when it is not in this list (any more). */
function chosenRepo(repos: string[]): string {
  return repos.includes(pullRepo.value) ? pullRepo.value : '';
}

/** One repository at a time. Only there when there is more than one. */
function RepoFilter() {
  const repos = pullList.value?.repos ?? [];
  if (repos.length < 2) return null;
  return (
    <select
      class="input pulls-repo"
      aria-label="Repository"
      value={chosenRepo(repos)}
      onChange={(e) => (pullRepo.value = e.currentTarget.value)}
    >
      <option value="">All repositories</option>
      {repos.map((repo) => (
        <option key={repo} value={repo}>
          {repo}
        </option>
      ))}
    </select>
  );
}

/** The groups with only `repo`'s pull requests; a group left empty goes. */
function groupsOf(groups: PullGroup[], repo: string): PullGroup[] {
  if (!repo) return groups;
  const wanted = repo.toLowerCase();
  return groups
    .map((g) => ({ ...g, pulls: g.pulls.filter((p) => p.repo.toLowerCase() === wanted) }))
    .filter((g) => g.pulls.length > 0);
}

function PullListBody() {
  const data = pullList.value;
  const failed = pullListError.value;
  const retry = () => void loadPulls(true).catch(() => {});

  if (!data) {
    return failed ? (
      <ErrorState error={failed} onRetry={retry} />
    ) : (
      <CardListSkeleton count={4} compact label="Loading pull requests" />
    );
  }

  const error = failed ?? data.error;
  if (data.total === 0) {
    return error ? (
      <ErrorState error={error} onRetry={retry} />
    ) : (
      <EmptyState title="No open pull requests" description={EMPTY_HINT[data.scope]} />
    );
  }

  const repo = chosenRepo(data.repos);
  const groups = groupsOf(data.groups, repo);
  const more = repo ? data.more_by_repo[repo] : data.more;
  // One repository needs no repository name on every row.
  const showRepo = data.repos.length > 1 && !repo;
  return (
    <>
      {error && (
        <PullErrorLine
          error={error}
          onRetry={retry}
          // Old rows are still on screen, or some repositories are absent:
          // say which, so the list is not mistaken for the whole truth.
          prefix={failed || data.stale ? 'Not updated.' : 'Some are missing.'}
        />
      )}
      {groups.length === 0 && (
        <EmptyState title="No open pull requests" description={`Nothing is open in ${repo}.`} />
      )}
      {groups.map((group) => (
        <Group
          key={group.id + repo}
          group={group}
          showRepo={showRepo}
          showOrigin={data.scope === 'all'}
        />
      ))}
      {more > 0 && (
        <p class="pulls-hint muted">{more} more are open on GitHub.</p>
      )}
    </>
  );
}

/** Nothing to list and a reason why: one line and the one thing that helps. */
function ErrorState({ error, onRetry }: { error: PullError; onRetry: () => void }) {
  return (
    <EmptyState
      title={error.message}
      action={
        error.action === 'retry' ? (
          <Button onClick={onRetry}>Retry</Button>
        ) : error.action === 'connect' ? (
          <a class="btn btn-secondary btn-md" href={routeHref(SETTINGS_GITHUB)}>
            Connect GitHub
          </a>
        ) : undefined
      }
    />
  );
}

function Group({
  group,
  showRepo,
  showOrigin,
}: {
  group: PullGroup;
  showRepo: boolean;
  showOrigin: boolean;
}) {
  const [all, setAll] = useState(false);
  const hidden = all ? 0 : Math.max(0, group.pulls.length - GROUP_LIMIT);
  const shown = hidden ? group.pulls.slice(0, GROUP_LIMIT) : group.pulls;
  const headingId = `pulls-group-${group.id}`;

  return (
    <section class="pulls-group" aria-labelledby={headingId}>
      <h2 class="pulls-group-title" id={headingId}>
        {group.title}
        <span class="pulls-group-count">{group.pulls.length}</span>
      </h2>
      <ul class="pulls-list">
        {shown.map((pull) => (
          <PullRow
            key={`${pull.repo}#${pull.number}`}
            pull={pull}
            showRepo={showRepo}
            showOrigin={showOrigin}
          />
        ))}
      </ul>
      {hidden > 0 && (
        <button type="button" class="pulls-more" onClick={() => setAll(true)}>
          Show {hidden} more
        </button>
      )}
    </section>
  );
}

function PullRow({
  pull,
  showRepo,
  showOrigin,
}: {
  pull: ListedPull;
  showRepo: boolean;
  showOrigin: boolean;
}) {
  const meta = [
    showRepo ? `${pull.repo} #${pull.number}` : `#${pull.number}`,
    pull.summary,
    showOrigin && pull.origin ? ORIGIN_NAME[pull.origin.kind] : '',
  ].filter(Boolean);

  return (
    <li>
      <AppLink class="pull-row" path={`/pulls/${pull.repo}/${pull.number}`}>
        <span class="pull-row-text">
          <span class="pull-row-title">
            <PullTitle text={pull.title} />
          </span>
          <span class="pull-row-meta">{meta.join(' · ')}</span>
        </span>
        <Pill tone={LABEL_TONE[pull.label]}>{pull.label_text}</Pill>
      </AppLink>
    </li>
  );
}
