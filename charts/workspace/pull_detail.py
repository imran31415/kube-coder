"""Inside one pull request: why a check failed, what changed, what was said.

`github_pulls` answers "is this pull request fine?". This module answers the
next three questions, each with one GitHub request:

  * `fetch_check_log`: the part of a failed job's log that says why, or
    GitHub's own note on the check when the job never ran.
  * `fetch_files`: the changed files, each with its diff.
  * `fetch_conversation`: the description, then comments and reviews in order.

`log_excerpt` is pure, so the rule for picking the useful lines out of a job
log can be tested against real logs without a network.

Everything here only reads. Failures leave as a `PublishError` whose code is
a key of `github_pulls.USER_ERRORS`.
"""

import logging
import re

from github_pulls import pull_node, safe_url, shaped, user_error
from observability_logging import event
from publish_git import PublishError

#: A job log is read up to this size. A longer one is not shown: its end,
#: where the failure is, would be the part left out.
LOG_LIMIT = 8 * 1024 * 1024
EXCERPT_LINES = 100
LINE_LENGTH = 400
#: Lines kept after the last failure line: the traceback under it.
_AFTER_FAILURE = 12
#: Lines kept before the first failure line: its heading.
_BEFORE_FAILURE = 2
#: Lines kept before the error when no line names a failure.
_BEFORE_ERROR = 40
#: GitHub's own notes on a check that has no log: how many are read.
MAX_NOTES = 10

MAX_FILES = 100
PATCH_LINES = 400
#: All diffs of one answer together. Files past it are listed without one.
PATCH_BUDGET = 300_000

MAX_COMMENTS = 30
#: Characters of HTML, and of the plain text beside it. A tag cut in half at
#: the end is dropped by the page.
TEXT_LENGTH = 20_000
DESCRIPTION_LENGTH = 60_000

_TIMESTAMP = re.compile(r'^\d{4}-\d\d-\d\dT[\d:.]+Z ')
_COLOUR = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_ERROR = '##[error]'
_STEP = '##[group]Run '
#: The line GitHub writes where post-job clean-up begins. An error after it
#: (a cache that would not save) is rarely why the job failed.
_CLEANUP = 'Post job cleanup.'
#: How test runners and compilers start the line that names a failure:
#: unittest `FAIL:`/`ERROR:`, pytest `FAILED`, vitest ` FAIL `, go `--- FAIL:`,
#: tsc and rustc `error`.
_FAILURE = re.compile(r'^\s*(?:--- )?(?:FAIL|FAILED|ERROR|error)\b[\s:\[(]')

#: Three or more line breaks in plain text, with only spaces between them.
_GAPS = re.compile(r'\n\s*\n\s*\n+')

_REVIEW_NOTE = {'APPROVED': 'Approved', 'CHANGES_REQUESTED': 'Asked for changes'}

_CONVERSATION_QUERY = '''
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      bodyHTML
      bodyText
      comments(last: %d) {
        totalCount
        nodes { author { login } bodyHTML bodyText createdAt url }
      }
      reviews(last: %d) {
        totalCount
        nodes { author { login } state bodyHTML bodyText submittedAt url }
      }
    }
  }
}
''' % (MAX_COMMENTS, MAX_COMMENTS)


# ── a failed check's log ────────────────────────────────────────────────────

def log_excerpt(text):
    """The lines of a job log that say why it failed → `{'step', 'excerpt'}`.

    The end of a failed log is clean-up noise, and the `##[error]` line only
    says "exit code 1". The reason is earlier, where the test runner named
    what failed. The step that failed is the one with the last `##[error]`
    before post-job clean-up. So, inside it:

      * with failure lines (`FAIL: test_x`): up to `EXCERPT_LINES` lines
        ending just after the last one, so the summary and the last
        tracebacks are in, and starting at the first one when they all fit;
      * with none: the lines just before the error.

    The `##[error]` lines themselves close the excerpt. `step` is the command
    of the failed step, or '' when the log does not say."""
    lines = [_COLOUR.sub('', _TIMESTAMP.sub('', line)).rstrip()
             for line in text.splitlines()]
    cleanup = next((i for i, line in enumerate(lines) if line.strip() == _CLEANUP), len(lines))
    errors = [i for i, line in enumerate(lines) if line.startswith(_ERROR)]
    # The LAST error before clean-up: an earlier one may be a step allowed to
    # fail (continue-on-error), and the job failed where it stopped. With
    # none before clean-up, the job failed in its clean-up.
    before = [i for i in errors if i < cleanup]
    error = before[-1] if before else errors[0] if errors else len(lines)
    steps = [i for i in range(error) if lines[i].startswith(_STEP)]
    start = steps[-1] if steps else 0
    failures = [i for i in range(start, error) if _FAILURE.match(lines[i])]
    if failures:
        last = min(error, failures[-1] + _AFTER_FAILURE + 1)
        first = max(start, last - EXCERPT_LINES)
        if failures[0] >= first:
            # They all fit: drop the passing output above the first one, but
            # keep the two lines a test runner prints as its heading.
            first = max(first, failures[0] - _BEFORE_FAILURE)
    else:
        first, last = max(start, error - _BEFORE_ERROR), error
    end = cleanup if error < cleanup else len(lines)
    closing = [line for line in lines[error:end] if line.startswith(_ERROR)][:5]
    kept = [line.replace(_ERROR, 'Error: ', 1)[:LINE_LENGTH] if line.startswith(_ERROR)
            else line[:LINE_LENGTH] for line in lines[first:last] + closing]
    return {'step': lines[start][len(_STEP):] if steps else '',
            'excerpt': '\n'.join(kept).strip('\n')}


def fetch_check_log(github, repo, job_id):
    """Why one check failed: `log_excerpt` of its job log.

    A job GitHub never started (a locked account, no runner) and a check that
    is not a GitHub Actions job have no log. GitHub's own notes on the check
    are the answer then, and also when GitHub refuses the log itself. Raises `log_unavailable` when there is neither, and
    `log_too_long` past `LOG_LIMIT`."""
    job = int(job_id)
    try:
        text, cut = github.request_text(f'repos/{repo}/actions/jobs/{job}/logs', LOG_LIMIT)
    except PublishError as e:
        if e.code == 'permission_denied':
            # A login that may not read Actions logs may still read what
            # GitHub wrote on the check. Only with nothing there is it a
            # refusal.
            notes = _check_notes(github, repo, job)
            if notes:
                return {'step': '', 'excerpt': notes}
            raise
        if e.code != 'log_unavailable':
            raise
        text, cut = '', False
    if cut:
        raise PublishError('log_too_long', user_error('log_too_long')['message'], 404)
    if text.strip():
        return log_excerpt(text)
    notes = _check_notes(github, repo, job)
    if not notes:
        raise PublishError('log_unavailable', user_error('log_unavailable')['message'], 404)
    return {'step': '', 'excerpt': notes}


def _check_notes(github, repo, job):
    """What GitHub wrote on a failed check, one note a line. '' when it wrote
    nothing, or would not say: the caller then answers "no log" as before."""
    try:
        rows = github.request(f'repos/{repo}/check-runs/{job}/annotations?per_page={MAX_NOTES}')
    except PublishError as e:
        event('workspace', 'pulls.check_notes_failed', logging.INFO, repo=repo, job=job, code=e.code)
        return ''
    notes = [str(row.get('message') or '').strip()[:LINE_LENGTH]
             for row in rows if isinstance(row, dict) and row.get('annotation_level') == 'failure'
             ] if isinstance(rows, list) else []
    return '\n'.join(note for note in notes if note)


# ── the changed files ───────────────────────────────────────────────────────

def fetch_files(github, repo, number):
    """The changed files, in GitHub's order → `{'files', 'truncated'}`.

    Each file has `path`, `status`, `additions`, `deletions` and `patch`.
    `patch_cut` is True when the diff is longer than what is sent, or was
    left out to keep the answer small; GitHub itself sends no patch for a
    binary or very large file, which is `patch` '' with `patch_cut` False."""
    rows = github.request(f'repos/{repo}/pulls/{int(number)}/files?per_page={MAX_FILES}')
    return shaped(lambda: _files(rows), repo=repo, number=number)


def _files(rows):
    files, budget = [], PATCH_BUDGET
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        lines = str(row.get('patch') or '').split('\n')
        patch = '\n'.join(lines[:PATCH_LINES]) if budget > 0 else ''
        budget -= len(patch)
        files.append({
            'path': str(row.get('filename') or ''),
            'status': str(row.get('status') or ''),
            'additions': int(row.get('additions') or 0),
            'deletions': int(row.get('deletions') or 0),
            'patch': patch,
            'patch_cut': bool(row.get('patch')) and (not patch or len(lines) > PATCH_LINES),
        })
    return {'files': files, 'truncated': len(files) >= MAX_FILES}


# ── the conversation ────────────────────────────────────────────────────────

def _html(text, length):
    """Text someone wrote, laid out by GitHub (headings, tables, links,
    pictures) and cut to `length`. It is still text from a stranger: whoever
    shows it sanitises it."""
    return str(text or '').strip()[:length]


def _plain(text, length):
    """The same text without its layout, for scripts that read the API: long
    gaps closed and cut to `length`."""
    return _GAPS.sub('\n\n', str(text or '')).strip()[:length]


def _cut(node, length):
    """True when `_plain` or `_html` would leave the end of `node`'s body out."""
    return (len(_plain(node.get('bodyText'), length + 1)) > length
            or len(_html(node.get('bodyHTML'), length + 1)) > length)


def _entry(node, at, note=''):
    return {'author': str((node.get('author') or {}).get('login') or ''),
            'text': _plain(node.get('bodyText'), TEXT_LENGTH),
            'html': _html(node.get('bodyHTML'), TEXT_LENGTH),
            'truncated': _cut(node, TEXT_LENGTH),
            'note': note, 'at': str(node.get(at) or ''),
            'url': safe_url(node.get('url')) or ''}


def fetch_conversation(github, repo, number):
    """The description, then comments and reviews, oldest first →
    `{'description', 'description_html', 'description_truncated',
    'comments', 'more'}`.

    Each body is sent twice: as plain text (`description`, a comment's
    `text`) and as the HTML GitHub made of it (`description_html`, `html`).
    `description_truncated`, and a comment's `truncated`, are True when its
    end was left out for length: the whole of it is only on GitHub.

    A review with nothing written and no verdict (only comments on lines of
    code) is left out. `more` counts older entries that were not read."""
    node, _ = pull_node(github, _CONVERSATION_QUERY, repo, int(number))
    return shaped(lambda: _conversation(node), repo=repo, number=number)


def _conversation(node):
    comments, reviews = node.get('comments') or {}, node.get('reviews') or {}
    entries = [_entry(c, 'createdAt') for c in comments.get('nodes') or [] if c]
    for review in reviews.get('nodes') or []:
        note = _REVIEW_NOTE.get((review or {}).get('state'), '')
        if review and (note or review.get('bodyHTML')):
            entries.append(_entry(review, 'submittedAt', note))
    read = len(comments.get('nodes') or []) + len(reviews.get('nodes') or [])
    total = int(comments.get('totalCount') or 0) + int(reviews.get('totalCount') or 0)
    return {'description': _plain(node.get('bodyText'), DESCRIPTION_LENGTH),
            'description_html': _html(node.get('bodyHTML'), DESCRIPTION_LENGTH),
            'description_truncated': _cut(node, DESCRIPTION_LENGTH),
            'comments': sorted(entries, key=lambda e: e['at']),
            'more': max(0, total - read)}
