"""Read a pull request and its checks from GitHub.

Publishing (`publish_github.py`) writes to GitHub. This module only reads, so
the dashboard can show a pull request's state without sending anyone to
github.com.

Three layers, kept apart so each can be tested alone:

  * pure shaping: `check_state`, `count_checks`, `merge_view`, `label_for`,
    `summary_for`, `note_for`, `normalize_pull`. No network, no clock.
  * GitHub I/O: `fetch_pull`. One GraphQL request for one pull request.
  * `PullReader`: a short cache in front of `fetch_pull` that also keeps the
    last good answer, so a GitHub outage shows old data marked stale instead of
    an empty panel.

Every failure leaves here as a `PublishError` whose `code` is a key of
`USER_ERRORS`. The HTTP layer never has to guess what to tell the user.
"""

import logging
import threading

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
    'invalid': ('That is not a valid pull request.', ''),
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

_PULL_QUERY = '''
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number title url state isDraft merged mergeable mergeStateStatus
      reviewDecision headRefOid headRefName baseRefName updatedAt
      author { login }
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
''' % MAX_CHECKS


# ── pure shaping ────────────────────────────────────────────────────────────

def check_state(node):
    """One GitHub check → `passed`, `failed`, `running` or `skipped`."""
    if node.get('__typename') == 'StatusContext':
        return _STATUS_CONTEXT_STATE.get(node.get('state') or '', 'failed')
    if node.get('status') != 'COMPLETED':
        return 'running'
    return _CONCLUSION_STATE.get(node.get('conclusion') or '', 'failed')


def normalize_check(node):
    is_status = node.get('__typename') == 'StatusContext'
    return {
        'id': '' if is_status else str(node.get('databaseId') or ''),
        'name': str(node.get('context' if is_status else 'name') or 'check'),
        'state': check_state(node),
        'url': str(node.get('targetUrl' if is_status else 'detailsUrl') or ''),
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


def label_for(state, draft, checks, review, merge):
    """The one label a pull request gets. First rule that matches wins."""
    if state in ('merged', 'closed'):
        return state
    if draft:
        return 'draft'
    if merge['reason'] == 'conflicts':
        return 'conflicts'
    if checks['failed']:
        return 'checks_failing'
    if checks['running']:
        return 'running'
    if review in ('changes_requested', 'required'):
        return 'review_needed'
    if merge['can_merge'] is False:
        return 'blocked'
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


def normalize_pull(repo, node):
    """GitHub's pull request node → the shape every client renders."""
    state = 'merged' if node.get('merged') else str(node.get('state') or 'OPEN').lower()
    draft = bool(node.get('isDraft'))
    commits = ((node.get('commits') or {}).get('nodes') or [{}])
    rollup = ((commits[0].get('commit') or {}).get('statusCheckRollup') or {})
    contexts = rollup.get('contexts') or {}
    checks = count_checks(
        [normalize_check(n) for n in (contexts.get('nodes') or []) if n],
        contexts.get('totalCount'))
    review = _REVIEW.get(node.get('reviewDecision') or '', 'none')
    merge = merge_view(state, draft, node.get('mergeable'), node.get('mergeStateStatus'))
    label = label_for(state, draft, checks, review, merge)
    return {
        'repo': repo,
        'number': node.get('number'),
        'title': str(node.get('title') or ''),
        'url': str(node.get('url') or ''),
        'author': str((node.get('author') or {}).get('login') or ''),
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


def fetch_pull(github, repo, number):
    """One pull request, read live. Raises `PublishError` on any failure."""
    owner, name = repo.split('/', 1)
    data, errors = github.graphql(
        _PULL_QUERY, {'owner': owner, 'name': name, 'number': number})
    node = (data.get('repository') or {}).get('pullRequest')
    if not node:
        code = _error_code(errors) if errors else 'not_found'
        raise PublishError(code, user_error(code)['message'],
                           404 if code == 'not_found' else 502)
    pull = normalize_pull(repo, node)
    if errors:
        # The pull request came back but part of it was refused, which is what
        # a token without the Checks permission does. Show what we have and
        # say why the rest is missing.
        code = _error_code(errors)
        pull['error'] = user_error(
            'checks_denied' if code == 'permission_denied' else code)
    return pull


# ── cache + last good answer ────────────────────────────────────────────────

class PullReader:
    """`fetch_pull` behind a short cache, with a stale fallback.

    Several open pages polling the same pull request cost one GitHub request
    per TTL. When GitHub fails, the last good answer is returned marked
    `stale` with the reason, so the panel never goes blank.
    """

    MAX_ENTRIES = 128

    def __init__(self, github, fetch=fetch_pull):
        self._github, self._fetch = github, fetch
        self._lock = threading.Lock()
        self._entries = {}   # (repo, number) -> {'cache': StampedCache, 'last': pull}

    def _entry(self, key):
        with self._lock:
            entry = self._entries.pop(key, None) or {
                'cache': poll_cache.StampedCache('KC_PULL_STATUS_TTL', 15),
                'last': None}
            self._entries[key] = entry          # re-insert: most recent last
            while len(self._entries) > self.MAX_ENTRIES:
                self._entries.pop(next(iter(self._entries)))
            return entry

    def get(self, repo, number, fresh=False):
        entry = self._entry((repo.lower(), number))
        try:
            pull = entry['cache'].get_or_compute(
                lambda: self._fetch(self._github, repo, number),
                use_cache=not fresh)
        except PublishError as e:
            event('workspace', 'pulls.read_failed', logging.WARNING,
                  repo=repo, number=number, code=e.code)
            if entry['last'] is None or e.code == 'not_found':
                raise
            return {**entry['last'], 'stale': True, 'error': user_error(e.code)}
        entry['last'] = pull
        return pull
