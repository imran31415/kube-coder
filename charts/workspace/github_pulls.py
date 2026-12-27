"""Read a pull request and its checks from GitHub.

Publishing (`publish_github.py`) writes to GitHub. This module only reads, so
the dashboard can show a pull request's state without sending anyone to
github.com.

Three layers, kept apart so each can be tested alone:

  * pure shaping: `check_state`, `count_checks`, `merge_view`, `label_for`,
    `summary_for`, `note_for`, `normalize_pull`. No network, no clock.
  * GitHub I/O: `fetch_pull`, `fetch_open_pulls` and `fetch_pulls`. One
    GraphQL request for one pull request, for one repository's open ones, or
    for a named few of one repository.
  * `PullReader`: a short cache in front of both that also keeps the last good
    answer, so a GitHub outage shows old data marked stale instead of an empty
    panel.
  * `group_pulls`: the list page's groups, in the order they are shown.

What is inside one pull request (a failed check's log, the changed files,
the conversation) is read by `pull_detail.py`, through `PullReader.read`.

Every failure leaves here as a `PublishError` whose `code` is a key of
`USER_ERRORS`. The HTTP layer never has to guess what to tell the user.
"""

import copy
import logging
import threading
import time
import urllib.parse

import poll_cache
from observability_logging import event
from publish_git import PublishError

#: What the user reads for each failure: one short line, and the one action
#: that helps. `action` is a hint for the client (`retry`, `connect`, `open`).
USER_ERRORS = {
    'auth_required': ('GitHub is not connected.', 'connect'),
    'permission_denied': ('GitHub did not allow reading this pull request.', 'open'),
    'checks_denied': ('GitHub did not allow reading checks.', 'open'),
    'rate_limited': ('GitHub is busy. Trying again soon.', ''),
    'github_unavailable': ('Could not reach GitHub.', 'retry'),
    'not_found': ('This pull request no longer exists.', ''),
    'log_unavailable': ('No log for this check.', 'open'),
    'log_too_long': ('This log is too long to show here.', 'open'),
    'invalid': ('That is not a valid pull request.', ''),
    # Running checks again and merging (`pull_actions`).
    'action_denied': ('GitHub did not allow that.', 'open'),
    'rerun_unavailable': ('These checks cannot be run again from here.', 'open'),
    'rerun_refused': ('GitHub did not start them again.', 'open'),
    'pr_closed': ('This pull request is already closed.', ''),
    'stale': ('It changed since you looked. Check it again.', ''),
    'merge_conflict': ('GitHub did not merge it.', 'open'),
    'human_required': ('Sign in to the dashboard to merge.', ''),
    'draft': ('It is a draft. Mark it ready for review first.', 'open'),
    'not_workspace_repo': ('Only pull requests of this workspace can be changed here.', 'open'),
}

LABEL_TEXT = {
    'merged': 'Merged',
    'closed': 'Closed',
    'draft': 'Draft',
    'conflicts': 'Conflicts',
    'checks_failing': 'Checks failing',
    'running': 'Running',
    'review_needed': 'Review needed',
    'blocked': 'Blocked',
    'ready': 'Ready',
    'no_checks': 'No checks',
    'checks_unknown': 'Checks unknown',
    'checking': 'Checking',
}

#: GitHub's check-run conclusions, folded into the four states the UI shows.
_CONCLUSION_STATE = {
    'SUCCESS': 'passed',
    'NEUTRAL': 'skipped',
    'SKIPPED': 'skipped',
}
_STATUS_CONTEXT_STATE = {
    'SUCCESS': 'passed',
    'PENDING': 'running',
    'EXPECTED': 'running',
}

#: `mergeStateStatus` → (can_merge, reason, text). `None` means GitHub has not
#: worked it out yet. Text is empty when there is nothing the user must do.
_MERGE_STATES = {
    'CLEAN': (True, 'ready', ''),
    'HAS_HOOKS': (True, 'ready', ''),
    'UNSTABLE': (True, 'unstable', 'GitHub still allows merging.'),
    'DIRTY': (False, 'conflicts', 'Fix the conflicts before merging.'),
    'BLOCKED': (False, 'blocked', 'GitHub is waiting for a required check or review.'),
    'BEHIND': (False, 'behind', 'Update the branch before merging.'),
    'DRAFT': (False, 'draft', 'Mark it ready for review before merging.'),
}

_REVIEW = {
    'APPROVED': 'approved',
    'CHANGES_REQUESTED': 'changes_requested',
    'REVIEW_REQUIRED': 'required',
}

#: What the reviewers still owe, as the one sentence to show.
_REVIEW_NOTE = {
    'changes_requested': 'A reviewer asked for changes.',
    'required': 'Waiting for a review.',
}

#: GitHub returns at most this many checks per request. More than this on one
#: commit is rare; the counts then cover the first page and say so.
MAX_CHECKS = 100

#: How many open pull requests one repository contributes to the list, newest
#: activity first. Measured on a repository with 600 open ones: 20 take about
#: 3 seconds, 50 time out on GitHub's side.
LIST_SIZE = 20

#: How many requests of `LIST_SIZE` named pull requests one list read may
#: make while looking for open ones among merged and closed ones.
MAX_NAMED_BATCHES = 3

#: The fields both queries read, so a row in the list and the strip on a card
#: are labelled from the same facts.
_PULL_FIELDS = '''
      number title url state isDraft merged mergeable mergeStateStatus
      reviewDecision headRefOid headRefName baseRefName updatedAt
      author { login }'''

_PULL_QUERY = '''
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {%s
      commits(last: 1) { nodes { commit { statusCheckRollup {
        contexts(first: %d) {
          totalCount
          nodes {
            __typename
            ... on CheckRun { databaseId name status conclusion detailsUrl }
            ... on StatusContext { context state targetUrl }
          }
        }
      } } } }
    }
  }
}
''' % (_PULL_FIELDS, MAX_CHECKS)

# A list asks for check COUNTS only. Every check of every pull request made
# the same request three times slower and half a megabyte long.
_PULL_COUNTED = _PULL_FIELDS + '''
      commits(last: 1) { nodes { commit { statusCheckRollup {
        contexts {
          checkRunCountsByState { state count }
          statusContextCountsByState { state count }
        }
      } } } }'''

_LIST_QUERY = '''
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: %d,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      totalCount
      nodes {%s
      }
    }
  }
}
''' % (LIST_SIZE, _PULL_COUNTED)


def _named_query(numbers):
    """One request for several pull requests of one repository, each under
    its own alias (`p12`). The numbers are integers, formatted as such."""
    pulls = ''.join('    p%d: pullRequest(number: %d) {%s\n    }\n' % (n, n, _PULL_COUNTED)
                    for n in numbers)
    return ('query($owner: String!, $name: String!) {\n'
            '  repository(owner: $owner, name: $name) {\n%s  }\n}\n' % pulls)

#: A check run's state in the counts → the four states the UI shows. Anything
#: not named here (failure, cancelled, timed out, …) counts as failed.
_RUN_COUNT_STATE = {
    'SUCCESS': 'passed',
    'NEUTRAL': 'skipped',
    'SKIPPED': 'skipped',
    'IN_PROGRESS': 'running',
    'PENDING': 'running',
    'QUEUED': 'running',
    'REQUESTED': 'running',
    'WAITING': 'running',
}

#: The list page's groups, in the order they are shown, and the labels in
#: each. Merged and closed pull requests are not listed at all.
GROUPS = (
    ('needs_you', 'Needs you',
     ('checks_failing', 'checks_unknown', 'conflicts', 'review_needed', 'blocked')),
    ('running', 'Running', ('running', 'checking')),
    ('ready', 'Ready', ('ready', 'no_checks')),
    ('draft', 'Drafts', ('draft',)),
)


# ── pure shaping ────────────────────────────────────────────────────────────

def check_state(node):
    """One GitHub check → `passed`, `failed`, `running` or `skipped`."""
    if node.get('__typename') == 'StatusContext':
        return _STATUS_CONTEXT_STATE.get(node.get('state') or '', 'failed')
    if node.get('status') != 'COMPLETED':
        return 'running'
    return _CONCLUSION_STATE.get(node.get('conclusion') or '', 'failed')


def safe_url(value):
    """`value` when it is an absolute http(s) address, else None.

    A check's link is set by whoever reports the check (any GitHub App or
    commit status), not by GitHub, and every client puts it in an `href`. So a
    `javascript:` or `data:` link, a relative path or anything that does not
    parse as a web address with a host is dropped here."""
    if not isinstance(value, str) or value != value.strip() \
            or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return None
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
        return None
    return value


def normalize_check(node):
    is_status = node.get('__typename') == 'StatusContext'
    return {
        'id': '' if is_status else str(node.get('databaseId') or ''),
        'name': str(node.get('context' if is_status else 'name') or 'check'),
        'state': check_state(node),
        'url': safe_url(node.get('targetUrl' if is_status else 'detailsUrl')),
    }


def count_checks(items, total=None):
    """Counts per state, with failed checks first so the UI can show them
    without sorting."""
    order = {'failed': 0, 'running': 1, 'passed': 2, 'skipped': 3}
    items = sorted(items, key=lambda c: (order[c['state']], c['name'].lower()))
    counts = {state: 0 for state in order}
    for item in items:
        counts[item['state']] += 1
    total = len(items) if total is None else max(total, len(items))
    return {**counts, 'total': total, 'items': items,
            'truncated': total > len(items)}


def tally_checks(contexts):
    """Check counts from the list query, in the shape `count_checks` returns.
    There are no items: a list row shows the counts, the detail view reads
    the checks themselves."""
    counts = {'failed': 0, 'running': 0, 'passed': 0, 'skipped': 0}
    for key, states in (('checkRunCountsByState', _RUN_COUNT_STATE),
                        ('statusContextCountsByState', _STATUS_CONTEXT_STATE)):
        for row in _list(contexts.get(key)):
            row = _dict(row)
            counts[states.get(row.get('state') or '', 'failed')] += int(row.get('count') or 0)
    return {**counts, 'total': sum(counts.values()), 'items': [], 'truncated': False}


def merge_view(state, draft, mergeable, merge_state):
    """Whether GitHub will merge this now, and the one thing to do if not."""
    if state != 'open':
        return {'can_merge': False, 'reason': state, 'text': ''}
    if draft:
        can, reason, text = _MERGE_STATES['DRAFT']
    elif mergeable == 'CONFLICTING':
        can, reason, text = _MERGE_STATES['DIRTY']
    else:
        can, reason, text = _MERGE_STATES.get(
            merge_state, (None, 'checking', 'GitHub is still checking if this can merge.'))
    return {'can_merge': can, 'reason': reason, 'text': text}


def label_for(state, draft, checks, review, merge, complete=True):
    """The one label a pull request gets. First rule that matches wins.

    `complete` is False when not every check could be read (GitHub refused
    part of the answer, or there are more checks than one page). The label is
    then `checks_unknown`, never `ready` or `no_checks`: clients merge those
    without asking, and a check nobody saw may have failed."""
    if state in ('merged', 'closed'):
        return state
    if draft:
        return 'draft'
    if merge['reason'] == 'conflicts':
        return 'conflicts'
    if checks['failed']:
        return 'checks_failing'
    if not complete or checks['truncated']:
        return 'checks_unknown'
    if checks['running']:
        return 'running'
    if review in ('changes_requested', 'required'):
        return 'review_needed'
    if merge['can_merge'] is False:
        return 'blocked'
    if merge['can_merge'] is None:
        # GitHub works mergeability out lazily and has not yet. `ready` and
        # `no_checks` are merged without asking, so neither may stand in.
        return 'checking'
    return 'ready' if checks['total'] else 'no_checks'


def note_for(state, review, merge):
    """The one sentence about what still stands in the way, or ''.

    A draft or a conflict comes first: the author has to fix it before a
    review matters. After that, a review that is owed is more useful to read
    than GitHub's generic "blocked"."""
    if state != 'open':
        return ''
    if merge['reason'] in ('draft', 'conflicts'):
        return merge['text']
    return _REVIEW_NOTE.get(review) or merge['text']


def summary_for(state, checks):
    """The short line beside the label: check counts, zeros left out."""
    if state != 'open' or not checks['total']:
        return ''
    parts = [f"{checks[key]} {key}" for key in ('passed', 'failed', 'running')
             if checks[key]]
    return ', '.join(parts)


def _dict(value):
    """`value` if it is an object, else `{}`. GraphQL partial data can put a
    null (or, from a proxy, anything) where an object was asked for."""
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def normalize_pull(repo, node, partial=False):
    """GitHub's pull request node → the shape every client renders.

    `partial` is True when GitHub answered with errors next to the data, so
    the checks that came back may not be all of them."""
    state = 'merged' if node.get('merged') else str(node.get('state') or 'OPEN').lower()
    draft = bool(node.get('isDraft'))
    commits = _list(_dict(node.get('commits')).get('nodes'))
    commit = _dict(_dict(commits[0] if commits else None).get('commit'))
    contexts = _dict(_dict(commit.get('statusCheckRollup')).get('contexts'))
    if 'nodes' in contexts or not contexts:
        checks = count_checks(
            [normalize_check(n) for n in _list(contexts.get('nodes')) if isinstance(n, dict)],
            contexts.get('totalCount'))
    else:
        # A list answer carries the counts only.
        checks = tally_checks(contexts)
    review = _REVIEW.get(node.get('reviewDecision') or '', 'none')
    merge = merge_view(state, draft, node.get('mergeable'), node.get('mergeStateStatus'))
    label = label_for(state, draft, checks, review, merge, complete=not partial)
    return {
        'repo': repo,
        'number': node.get('number'),
        'title': str(node.get('title') or ''),
        'url': safe_url(node.get('url')) or '',
        'author': str(_dict(node.get('author')).get('login') or ''),
        'branch': str(node.get('headRefName') or ''),
        'base': str(node.get('baseRefName') or ''),
        'head_sha': str(node.get('headRefOid') or ''),
        'updated_at': str(node.get('updatedAt') or ''),
        'state': state,
        'draft': draft,
        'label': label,
        'label_text': LABEL_TEXT[label],
        'summary': summary_for(state, checks),
        'note': note_for(state, review, merge),
        'checks': checks,
        'review': review,
        'merge': merge,
        'stale': False,
        'error': None,
    }


def group_pulls(pulls):
    """Open pull requests → the list page's groups, empty ones left out.
    Within a group the most recently updated comes first."""
    by_label = {label: group for group, _, labels in GROUPS for label in labels}
    rows = {group: [] for group, _, _ in GROUPS}
    for pull in sorted(pulls, key=lambda p: p['updated_at'], reverse=True):
        if pull['label'] in by_label:
            rows[by_label[pull['label']]].append(pull)
    return [{'id': group, 'title': title, 'pulls': rows[group]}
            for group, title, _ in GROUPS if rows[group]]


def user_error(code):
    """`{code, message, action}` for a failure code; unknown codes read as an
    outage, which is the honest default."""
    if code not in USER_ERRORS:
        code = 'github_unavailable'
    message, action = USER_ERRORS[code]
    return {'code': code, 'message': message, 'action': action}


# ── GitHub I/O ──────────────────────────────────────────────────────────────

def _error_code(errors):
    """The failure a GraphQL error list stands for."""
    kinds = {str(e.get('type') or '') for e in errors if isinstance(e, dict)}
    if 'NOT_FOUND' in kinds:
        return 'not_found'
    if 'FORBIDDEN' in kinds:
        return 'permission_denied'
    if 'RATE_LIMITED' in kinds:
        return 'rate_limited'
    return 'github_unavailable'


def _fail(code):
    return PublishError(code, user_error(code)['message'],
                        404 if code == 'not_found' else 502)


def _repository(data, errors):
    """The repository of a GraphQL answer. Raises `PublishError` without one."""
    repository = data.get('repository') if isinstance(data, dict) else None
    if repository is None:
        # GitHub answers a repository this login cannot see exactly like one
        # that does not exist (`repository: null` + NOT_FOUND). That is
        # usually a missing permission, so it is never the final "no longer
        # exists": clients keep polling and offer to open it on GitHub.
        code = _error_code(errors) if errors else 'permission_denied'
        raise _fail('permission_denied' if code == 'not_found' else code)
    if not isinstance(repository, dict):
        raise _fail('github_unavailable')
    return repository


def shaped(build, **where):
    """`build()`, with a shape nobody expected answered as an outage (JSON
    error, stale fallback) instead of a crashed request. `where` names the
    thing read in the log."""
    try:
        return build()
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        event('workspace', 'pulls.unexpected_shape', logging.WARNING,
              error=type(e).__name__, **where)
        raise _fail('github_unavailable') from e


def _partial_error(errors):
    """What to tell the user when the data came back but part of it was
    refused, which is what a token without the Checks permission does."""
    code = _error_code(errors)
    return user_error('checks_denied' if code == 'permission_denied' else code)


def pull_node(github, query, repo, number):
    """Run `query` for one pull request → `(its node, the error list)`.
    Raises `PublishError` when the pull request did not come back."""
    owner, name = repo.split('/', 1)
    data, errors = github.graphql(query, {'owner': owner, 'name': name, 'number': number})
    errors = _list(errors)
    node = _repository(data, errors).get('pullRequest')
    if node is None:
        # The repository resolved and this number is not in it.
        raise _fail(_error_code(errors) if errors else 'not_found')
    if not isinstance(node, dict):
        raise _fail('github_unavailable')
    return node, errors


def fetch_pull(github, repo, number):
    """One pull request, read live. Raises `PublishError` on any failure."""
    node, errors = pull_node(github, _PULL_QUERY, repo, number)
    pull = shaped(lambda: normalize_pull(repo, node, partial=bool(errors)),
                  repo=repo, number=number)
    if errors:
        # Show what we have and say why the rest is missing.
        pull['error'] = _partial_error(errors)
    return pull


def _listed(repo, nodes, errors, more):
    """A list answer: `{'pulls', 'more', 'error'}`. `more` is how many were
    left out. With `errors` the checks may be incomplete, so every pull
    request is labelled as such and the answer says why."""
    pulls = shaped(lambda: [normalize_pull(repo, node, partial=bool(errors))
                            for node in nodes if isinstance(node, dict)], repo=repo)
    return {'pulls': pulls, 'more': more,
            'error': _partial_error(errors) if errors else None}


def fetch_open_pulls(github, repo):
    """One repository's open pull requests, most recently updated first.
    Raises `PublishError` on any failure."""
    owner, name = repo.split('/', 1)
    data, errors = github.graphql(_LIST_QUERY, {'owner': owner, 'name': name})
    errors = _list(errors)
    page = _repository(data, errors).get('pullRequests')
    if not isinstance(page, dict):
        raise _fail(_error_code(errors) if errors else 'github_unavailable')
    nodes = _list(page.get('nodes'))
    total = page.get('totalCount')
    return _listed(repo, nodes, errors,
                   max(0, total - len(nodes)) if isinstance(total, int) else 0)


def fetch_pulls(github, repo, numbers):
    """The named pull requests of one repository, with check counts.

    Read newest first, `LIST_SIZE` a request, until `LIST_SIZE` open ones
    are found or `MAX_NAMED_BATCHES` requests were made. A number stored
    long ago may since have merged, so taking only the newest `LIST_SIZE`
    would let newer merged ones push older open ones off the list. `more`
    counts the numbers not read, which may still be open; ones read and
    found merged or closed are not counted. One that no longer exists is
    left out. Raises `PublishError` when the repository itself cannot be
    read."""
    wanted = sorted({int(n) for n in numbers}, reverse=True)
    owner, name = repo.split('/', 1)
    nodes, errors, read = [], [], 0
    for _ in range(MAX_NAMED_BATCHES):
        batch = wanted[read:read + LIST_SIZE]
        if not batch:
            break
        data, found_errors = github.graphql(_named_query(batch), {'owner': owner, 'name': name})
        found = _repository(data, _list(found_errors))
        read += len(batch)
        nodes += [node for node in found.values() if isinstance(node, dict)]
        # A number that is gone comes back as null with a NOT_FOUND error.
        # That is not a refused part of the answer.
        errors += [e for e in _list(found_errors) if _dict(e).get('type') != 'NOT_FOUND']
        if sum(1 for node in nodes if node.get('state') == 'OPEN') >= LIST_SIZE:
            break
    return _listed(repo, nodes, errors, len(wanted) - read)


# ── cache + last good answer ────────────────────────────────────────────────

class PullReader:
    """GitHub reads behind a short cache, with a stale fallback and a backoff.

    One reader serves three kinds of read: one pull request with every check
    (`get`), one repository's open pull requests (`open_pulls`) and a named
    few of one repository (`pulls`). Each thing read has its own entry, and
    the rules below hold for every one of them.

    Several open pages polling the same thing cost one GitHub request per
    TTL: callers take turns, so the ones that arrive while a read is running
    get its answer instead of starting their own. When GitHub fails, the last
    good answer is returned marked `stale` with the reason, so the panel never
    goes blank.

    A failure is remembered too. The token behind these reads also publishes
    Builds and reads GitHub Issues boards, so while GitHub rate-limits or is
    down, every open tab and phone polling every 15 seconds must not keep
    asking it. After a failure GitHub is not asked again for that entry until
    a backoff window has passed: the `Retry-After` or rate-limit reset GitHub
    sent when there was one, otherwise a wait that doubles with each failure
    in a row. Inside the window the last good answer (or the same failure) is
    served without a request. `fresh` (the Retry button) skips the cache but
    not the window, and is honoured at most once every `FRESH_MIN_INTERVAL`
    seconds per entry.
    """

    MAX_ENTRIES = 128
    #: (environment variable, default seconds) an answer is reused for.
    PULL_TTL = ('KC_PULL_STATUS_TTL', 15)
    LIST_TTL = ('KC_PULL_LIST_TTL', 30)
    #: Seconds between two reads that skip the cache (`KC_PULL_FRESH_MIN`).
    FRESH_MIN_INTERVAL = 10
    #: First wait after a failure, by code; it doubles while failures repeat.
    BACKOFF = {'github_unavailable': 30, 'permission_denied': 60}
    MAX_BACKOFF = 300
    #: Wait after a rate limit when GitHub did not say how long.
    RATE_LIMIT_BACKOFF = 60
    #: Longest wait a `Retry-After` or reset is trusted for.
    MAX_RATE_LIMIT_WAIT = 900

    def __init__(self, github, fetch=fetch_pull, fetch_list=fetch_open_pulls,
                 fetch_named=fetch_pulls, clock=time.monotonic):
        self._github, self._fetch, self._clock = github, fetch, clock
        self._fetch_list, self._fetch_named = fetch_list, fetch_named
        self._lock = threading.Lock()
        self._entries = {}   # key -> entry, least recently used first
        self._merged = {}    # repo -> numbers GitHub said are merged (final)

    def _entry(self, key):
        with self._lock:
            entry = self._entries.pop(key, None) or {
                'lock': threading.Lock(), 'last': None, 'at': None,
                'fresh_at': None, 'fail': None}
            self._entries[key] = entry          # re-insert: most recent last
            while len(self._entries) > self.MAX_ENTRIES:
                self._entries.pop(next(iter(self._entries)))
            return entry

    def _wait_after(self, err, count):
        """Seconds to leave GitHub alone after the `count`-th failure in a row."""
        if err.code == 'rate_limited':
            hint = getattr(err, 'retry_after', None)
            if isinstance(hint, (int, float)) and hint > 0:
                return min(float(hint), self.MAX_RATE_LIMIT_WAIT)
            return min(self.RATE_LIMIT_BACKOFF * 2 ** (count - 1),
                       self.MAX_RATE_LIMIT_WAIT)
        base = self.BACKOFF.get(err.code)
        if base is None:
            return 0
        return min(base * 2 ** (count - 1), self.MAX_BACKOFF)

    @staticmethod
    def _fallback(entry, code):
        """The last good answer marked stale, or the failure itself."""
        if entry['last'] is None or code == 'not_found':
            raise _fail(code)
        return {**copy.deepcopy(entry['last']), 'stale': True,
                'error': user_error(code)}

    def _read(self, key, ttl, compute, fresh, **where):
        """`compute()` for this key, behind its cache and its backoff window.
        `where` names the thing read in the failure log."""
        entry = self._entry(key)
        with entry['lock']:
            now = self._clock()
            fail = entry['fail']
            if fail and now < fail['until']:
                return self._fallback(entry, fail['code'])
            if fresh:
                gap = poll_cache.env_seconds('KC_PULL_FRESH_MIN', self.FRESH_MIN_INTERVAL)
                fresh = entry['fresh_at'] is None or now - entry['fresh_at'] >= gap
            if not fresh and entry['last'] is not None and fail is None \
                    and now - entry['at'] < poll_cache.env_seconds(*ttl):
                return copy.deepcopy(entry['last'])
            if fresh:
                entry['fresh_at'] = now
            try:
                value = compute()
            except PublishError as e:
                # The window starts when the failure arrives, not when the
                # read began: a read that hung for the 30 s timeout would
                # otherwise come back with its window already over, and every
                # caller queued behind it would ask GitHub again in turn.
                now = self._clock()
                event('workspace', 'pulls.read_failed', logging.WARNING,
                      code=e.code, **where)
                count = (fail['count'] if fail else 0) + 1
                wait = self._wait_after(e, count)
                entry['fail'] = ({'code': e.code, 'until': now + wait, 'count': count}
                                 if wait else None)
                if e.code == 'not_found':
                    entry['last'] = None
                return self._fallback(entry, e.code)
            # Same for the TTL: it counts from when the answer arrived.
            entry.update(last=copy.deepcopy(value), at=self._clock(), fail=None)
            return value

    def expire(self, repo):
        """After a write to a pull request of `repo`: the next read of
        anything in that repository asks GitHub, instead of answering with
        what was true before the write or waiting out a backoff. A read already running is waited
        for, so its older answer cannot land after this."""
        with self._lock:
            entries = [entry for key, entry in self._entries.items()
                       if key[0] == repo.lower()]
        for entry in entries:
            with entry['lock']:
                # The backoff too: it was waiting out a GitHub that has
                # since accepted a write, and the page wants the result now.
                entry['at'], entry['fail'] = float('-inf'), None

    def read(self, key, fetch, fresh=False, **where):
        """Any other read of one pull request (`pull_detail`), behind the
        same cache and stale fallback. `fetch` takes the GitHub client and
        returns a dict; `where` is logged if it fails."""
        return self._read(key, self.LIST_TTL, lambda: fetch(self._github), fresh, **where)

    def get(self, repo, number, fresh=False):
        """One pull request with every check."""
        return self._read(
            (repo.lower(), number), self.PULL_TTL,
            lambda: self._fetch(self._github, repo, number), fresh,
            repo=repo, number=number)

    def open_pulls(self, repo, fresh=False):
        """One repository's open pull requests, with check counts."""
        return self._read(
            (repo.lower(), 'open'), self.LIST_TTL,
            lambda: self._fetch_list(self._github, repo), fresh, repo=repo)

    def pulls(self, repo, numbers, fresh=False):
        """The named pull requests of one repository, with check counts.
        One GitHub has said is merged is not asked about again: merged is
        final, and reading it again would only delay the open ones."""
        with self._lock:
            merged = set(self._merged.get(repo.lower(), ()))
        numbers = tuple(sorted({int(n) for n in numbers} - merged))

        def fetch():
            answer = self._fetch_named(self._github, repo, numbers)
            done = {p['number'] for p in answer['pulls'] if p.get('state') == 'merged'}
            if done:
                with self._lock:
                    self._merged.setdefault(repo.lower(), set()).update(done)
            return answer

        return self._read((repo.lower(), numbers), self.LIST_TTL, fetch, fresh, repo=repo)
